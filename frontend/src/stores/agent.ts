/** Agent 会话状态：会话列表、对话历史、流式缓冲、工具调用与二次确认。
 *  /ai/chat 为 SSE（delta / tool_call / tool_result / done / error）；
 *  写类工具 needConfirm=true，必须由 ToolCallCard 确认后以 confirmToolCalls 回传才会执行。
 */
import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api, postSSE, ApiError } from '@/lib/api'
import { usePlanStore } from './plan'

/** 写工具 → 受影响的数据域：写工具执行成功后据此刷新对应看板。 */
const WRITE_DOMAINS: Record<string, string> = {
  add_plan_item: 'plan',
  move_plan_item: 'plan',
  rearrange_plan_times: 'plan',
  create_expense: 'expense',
  create_booking: 'booking',
  set_moment_public: 'moment',
  delete_trip: 'trip',
}

/** 工具中文标签：面板清单与工具卡片共用，避免直接把英文工具名暴露给用户。 */
export const TOOL_LABELS: Record<string, string> = {
  list_trips: '列出行程',
  get_plan: '读取行程安排',
  get_trip_days: '读取行程日',
  get_expenses: '读取费用',
  search_poi: '搜索地点',
  get_bookings: '读取预订',
  get_transports: '读取交通',
  get_packing: '读取行李清单',
  get_moments: '读取旅途瞬间',
  get_shares: '读取分享链接',
  get_weather: '查询天气',
  add_plan_item: '新增行程条目',
  move_plan_item: '移动行程条目',
  create_booking: '新增预订',
  delete_trip: '删除行程',
  rearrange_plan_times: '重排计划时间',
  set_moment_public: '设置瞬间公开',
  create_expense: '新增费用',
}

/** 取工具中文标签；后端新增工具时回退原名，不影响展示。 */
export function toolLabel(name: string): string {
  return TOOL_LABELS[name] ?? name
}

export type ToolCallStatus = 'running' | 'pending' | 'done' | 'cancelled' | 'error'

export interface ToolCall {
  toolCallId: string
  name: string
  arguments: Record<string, unknown>
  needConfirm: boolean
  permission?: string | null
  message?: string
  status: ToolCallStatus
  result?: unknown
  /** 该调用是否为写工具（一旦置真不再回退），用于写完成后触发看板刷新。 */
  wasWrite?: boolean
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant' | 'tool'
  content: string
  streaming?: boolean
  toolCalls?: ToolCall[]
}

export interface ConversationItem {
  id: string
  title?: string
  scope?: string
  created_at?: string
  updated_at?: string
}

interface DeltaData { delta?: string; content?: string; notice?: string }
interface ToolCallData {
  toolCallId?: string
  name?: string
  arguments?: Record<string, unknown> | string
  needConfirm?: boolean
  permission?: string | null
  message?: string
  confirmed?: boolean
}
interface ToolResultData { toolCallId?: string; name?: string; result?: unknown }
interface DoneData {
  conversationId?: string
  pendingConfirmation?: boolean
  toolCalls?: { toolCallId: string; name: string; arguments: Record<string, unknown> }[]
}
interface ErrorData { code?: number; message?: string }
interface HistoryRow { id?: string; role?: string; content?: string; toolCalls?: { toolCallId?: string; name?: string; arguments?: Record<string, unknown> }[]; tool_calls_json?: string; toolCallId?: string; tool_call_id?: string; toolResult?: unknown }

let seq = 0
function nextId(): string { return `m${Date.now().toString(36)}-${(seq++).toString(36)}` }

function parseArgs(raw: ToolCallData['arguments']): Record<string, unknown> {
  if (raw && typeof raw === 'object') return raw
  if (typeof raw === 'string') {
    try { return JSON.parse(raw) as Record<string, unknown> } catch { return {} }
  }
  return {}
}

export const useAgentStore = defineStore('agent', () => {
  const conversationId = ref('')
  const conversations = ref<ConversationItem[]>([])
  const provider = ref('')
  const model = ref('')
  const messages = ref<ChatMessage[]>([])
  const pendingCalls = ref<ToolCall[]>([])
  const streaming = ref(false)
  const streamBuffer = ref('')
  const error = ref('')
  /** 最近一轮对话关联的行程 id：写工具完成后用它重载行程看板。 */
  const lastTripId = ref('')
  let controller: AbortController | null = null
  /** 合并多次连续写完成后的行程看板重载，避免请求风暴。 */
  let planReloadTimer: ReturnType<typeof setTimeout> | null = null

  /** 供后端 _messages() 使用：只取 role/content，去掉本地展示字段。 */
  function wireMessages(): { role: string; content: string }[] {
    return messages.value
      .filter((m) => m.role !== 'tool' && (m.content || m.streaming))
      .map((m) => ({ role: m.role, content: m.content }))
  }

  function pushAssistant(): ChatMessage {
    const last = messages.value[messages.value.length - 1]
    if (last?.role === 'assistant' && last.streaming) return last
    const msg: ChatMessage = { id: nextId(), role: 'assistant', content: '', streaming: true, toolCalls: [] }
    messages.value.push(msg)
    return msg
  }

  function finishStream(): void {
    for (const m of messages.value) if (m.streaming) m.streaming = false
    streaming.value = false
  }

  function allToolCalls(): ToolCall[] {
    return messages.value.flatMap((m) => m.toolCalls ?? [])
  }

  function upsertCall(data: ToolCallData, status: ToolCallStatus): ToolCall | null {
    const id = data.toolCallId || nextId()
    const existing = allToolCalls().find((c) => c.toolCallId === id)
    if (existing) {
      existing.status = status
      if (data.needConfirm !== undefined) existing.needConfirm = data.needConfirm
      // 写标记一旦置真不再被后续事件（如确认回传的 needConfirm:false）覆盖
      if (data.needConfirm === true) existing.wasWrite = true
      if (data.permission) existing.permission = data.permission
      if (data.message) existing.message = data.message
      return existing
    }
    const msg = pushAssistant()
    const call: ToolCall = {
      toolCallId: id,
      name: data.name || 'tool',
      arguments: parseArgs(data.arguments),
      needConfirm: Boolean(data.needConfirm),
      permission: data.permission ?? null,
      message: data.message,
      status,
      wasWrite: Boolean(data.needConfirm),
    }
    msg.toolCalls = [...(msg.toolCalls ?? []), call]
    return call
  }

  /** 写工具执行成功后刷新对应看板：行程看板走 planStore 重载，其余派发全局事件。
   *  全环境健壮：单测中定时器可能跨文件触发，此时 pinia/store 已销毁，
   *  usePlanStore() 或其 load 可能抛错 / 返回非 thenable，必须 try/catch + Promise.resolve 兜底，
   *  避免产生未捕获异常导致测试进程以非零退出。 */
  function refreshAfterWrite(call: ToolCall): void {
    const domain = WRITE_DOMAINS[call.name] ?? 'misc'
    const inBrowser = typeof window !== 'undefined'
    if (domain === 'plan' && lastTripId.value) {
      if (planReloadTimer) clearTimeout(planReloadTimer)
      planReloadTimer = setTimeout(() => {
        planReloadTimer = null
        try {
          const store = usePlanStore()
          const res = store && typeof store.load === 'function'
            ? store.load(lastTripId.value)
            : undefined
          Promise.resolve(res).catch(() => {})
        } catch {
          /* pinia 已销毁 / 非浏览器环境：静默忽略 */
        }
      }, 250)
    }
    if (inBrowser) {
      try {
        window.dispatchEvent(new CustomEvent('flashtrip:data-refreshed', { detail: { domain, tool: call.name } }))
      } catch {
        /* 忽略 */
      }
    }
  }

  function handleEvent(event: string, data: unknown): void {
    const d = (data ?? {}) as Record<string, unknown>
    switch (event) {
      case 'delta': {
        const dd = d as DeltaData
        const chunk = dd.delta ?? dd.content ?? ''
        if (chunk) {
          streamBuffer.value += chunk
          pushAssistant().content = streamBuffer.value
        }
        if (dd.notice) {
          streamBuffer.value += `\n${dd.notice}\n`
          pushAssistant().content = streamBuffer.value
        }
        break
      }
      case 'tool_call': {
        const td = d as ToolCallData
        const status: ToolCallStatus = td.needConfirm ? 'pending' : 'running'
        const call = upsertCall(td, status)
        if (call && td.needConfirm && !pendingCalls.value.some((c) => c.toolCallId === call.toolCallId)) {
          pendingCalls.value.push(call)
        }
        break
      }
      case 'tool_result': {
        const tr = d as ToolResultData
        const call = allToolCalls().find((c) => c.toolCallId === tr.toolCallId)
        if (call) {
          call.result = tr.result
          call.status = 'done'
          if (call.wasWrite) refreshAfterWrite(call)
        }
        break
      }
      case 'done': {
        const dn = d as DoneData
        if (dn.conversationId) conversationId.value = dn.conversationId
        if (dn.pendingConfirmation && Array.isArray(dn.toolCalls)) {
          // 幂等恢复：即便前面的 tool_call 事件丢失/被覆盖，也要据此把写工具
          // 重建为 pending 并推入 pendingCalls，保证确认按钮与底部条立即出现。
          for (const raw of dn.toolCalls) {
            const call = upsertCall(
              { toolCallId: raw.toolCallId, name: raw.name, arguments: raw.arguments, needConfirm: true },
              'pending',
            )
            if (call) {
              call.wasWrite = true
              if (!pendingCalls.value.some((c) => c.toolCallId === call.toolCallId)) {
                pendingCalls.value.push(call)
              }
            }
          }
        }
        // done 到达即本轮结束：pendingConfirmation 时立刻解除 streaming，
        // 确认按钮无需等待 SSE 连接关闭即可点击，避免「要多点几次才确认」。
        finishStream()
        break
      }
      case 'error': {
        const ed = d as ErrorData
        error.value = ed.message || '对话生成失败'
        streamBuffer.value += `\n[错误] ${error.value}\n`
        pushAssistant().content = streamBuffer.value
        break
      }
      default:
        break
    }
  }

  /** 组装 /ai/chat 请求体公共字段：对话 + 会话 + 页面上下文 + 动态模型。 */
  function baseBody(context: Record<string, unknown>): Record<string, unknown> {
    const tid = context?.trip_id
    if (tid) lastTripId.value = String(tid)
    return {
      messages: wireMessages(),
      conversation_id: conversationId.value || undefined,
      context,
      ...context,
      ...(provider.value ? { provider: provider.value } : {}),
      ...(model.value ? { model: model.value } : {}),
    }
  }

  /** 发起一轮对话（或确认后回传）。 */
  function start(body: Record<string, unknown>): void {
    controller?.abort()
    streaming.value = true
    streamBuffer.value = ''
    error.value = ''
    controller = postSSE('/ai/chat', body, {
      onEvent: handleEvent,
      onError: (e) => { error.value = e.message; finishStream() },
      onDone: () => finishStream(),
    })
  }

  function send(text: string, context: Record<string, unknown>): void {
    const content = text.trim()
    if (!content || streaming.value) return
    messages.value.push({ id: nextId(), role: 'user', content })
    start(baseBody(context))
  }

  /** 用户点「确认」：把写工具以 confirmToolCalls 回传 /ai/chat，后端走同一套权限校验执行。 */
  function confirm(calls: ToolCall[], context: Record<string, unknown>): void {
    // 有待确认写工具时（pendingConfirmation done 已到）允许确认，即便 streaming 标志尚未归零。
    if (!calls.length || (streaming.value && !pendingCalls.value.length)) return
    for (const c of calls) c.status = 'running'
    pendingCalls.value = []
    start({
      ...baseBody(context),
      confirmToolCalls: calls.map((c) => ({
        toolCallId: c.toolCallId,
        name: c.name,
        // 删除行程是危险操作，必须回传 confirm:"yes" 后端才会执行
        arguments: c.name === 'delete_trip' ? { ...c.arguments, confirm: 'yes' } : c.arguments,
      })),
    })
  }

  /** 用户点「取消」：仅前端丢弃，不向后端发送任何写工具。 */
  function cancel(calls: ToolCall[]): void {
    for (const c of calls) c.status = 'cancelled'
    pendingCalls.value = []
  }

  async function stop(): Promise<void> {
    controller?.abort()
    controller = null
    finishStream()
    if (conversationId.value) {
      try { await api.post(`/ai/chat/${encodeURIComponent(conversationId.value)}/stop`) } catch { /* 忽略 */ }
    }
  }

  function reset(): void {
    controller?.abort()
    controller = null
    conversationId.value = ''
    messages.value = []
    pendingCalls.value = []
    streamBuffer.value = ''
    error.value = ''
    streaming.value = false
  }

  /** 设置本轮对话使用的供应商与模型（来自动态 /ai/models，不硬编码）。 */
  function setModel(nextProvider: string, nextModel: string): void {
    provider.value = nextProvider
    model.value = nextModel
  }

  /** 拉取历史会话列表。 */
  async function loadConversations(): Promise<ConversationItem[]> {
    try {
      conversations.value = await api.get<ConversationItem[]>('/ai/conversations')
    } catch (e) {
      if (e instanceof ApiError) error.value = e.message
      conversations.value = []
    }
    return conversations.value
  }

  /** 切换会话：加载该会话的历史消息并复用其 conversationId。 */
  async function renameConversation(id: string, title: string): Promise<void> {
    const updated = await api.patch<ConversationItem>(`/ai/conversations/${encodeURIComponent(id)}`, { title })
    conversations.value = conversations.value.map((item) => item.id === id ? { ...item, ...updated } : item)
  }

  async function deleteConversation(id: string): Promise<void> {
    await api.del(`/ai/conversations/${encodeURIComponent(id)}`)
    conversations.value = conversations.value.filter((item) => item.id !== id)
    if (conversationId.value === id) reset()
  }

  async function openConversation(id: string): Promise<void> {
    controller?.abort()
    controller = null
    streaming.value = false
    streamBuffer.value = ''
    try {
      const rows = await api.get<HistoryRow[]>(`/ai/conversations/${encodeURIComponent(id)}/messages`)
      conversationId.value = id
      // 逐条构建：工具结果行必须并入它对应的工具卡片。
      // 若用 rows.map 一次性生成，映射过程中 messages.value 仍是旧数组，结果会丢失。
      const built: ChatMessage[] = []
      const allCalls = (): ToolCall[] => built.flatMap((m) => m.toolCalls ?? [])
      const normCall = (raw: Record<string, unknown>, fallbackId: string): ToolCall => ({
        toolCallId: String(raw.toolCallId ?? raw.id ?? '') || fallbackId,
        name: String(raw.name ?? 'tool'),
        arguments: (raw.arguments && typeof raw.arguments === 'object' ? raw.arguments : {}) as Record<string, unknown>,
        needConfirm: false, status: 'done',
      })
      rows.forEach((row, index) => {
        let rawCalls: Record<string, unknown>[] = []
        if (Array.isArray(row.toolCalls)) rawCalls = row.toolCalls as Record<string, unknown>[]
        else if (row.tool_calls_json) {
          try {
            const parsed = JSON.parse(row.tool_calls_json)
            if (Array.isArray(parsed)) rawCalls = parsed as Record<string, unknown>[]
          } catch { rawCalls = [] }
        }
        const toolCalls: ToolCall[] = rawCalls.map((call, n) => normCall(call, `h${index}-t${n}`))
        if (row.role === 'tool') {
          // 工具结果行：并入已有卡片，不再单独生成气泡
          const resultId = String(row.toolCallId ?? row.tool_call_id ?? '')
          let call = resultId ? allCalls().find((item) => item.toolCallId === resultId) : undefined
          // 兜底：id 缺失或不匹配时（早期文本工具调用），按同名且尚无结果的最近卡片并入
          if (!call) {
            const name = row.toolCalls?.[0]?.name || ''
            const candidates = allCalls().filter((c) => c.result === undefined)
            call = name ? [...candidates].reverse().find((c) => c.name === name) : candidates[candidates.length - 1]
          }
          if (call) { call.result = row.toolResult ?? row.content; call.status = 'done' }
          return
        }
        built.push({
          id: row.id || `h${index}`,
          role: row.role === 'user' ? 'user' as const : 'assistant' as const,
          content: row.content ?? '', toolCalls,
        })
      })
      messages.value = built
      pendingCalls.value = []
      error.value = ''
    } catch (e) {
      error.value = e instanceof ApiError ? e.message : '会话消息加载失败，请稍后重试'
    }
  }

  /** 新建会话：清空当前对话，保留已选模型偏好。 */
  function newConversation(): void {
    reset()
  }

  return {
    conversationId, conversations, provider, model,
    messages, pendingCalls, streaming, streamBuffer, error,
    send, confirm, cancel, stop, reset, setModel,
    loadConversations, openConversation, renameConversation, deleteConversation, newConversation,
  }
})
