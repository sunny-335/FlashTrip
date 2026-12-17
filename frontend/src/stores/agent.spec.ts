/** agent store 事件处理回归测试：定位「确认按钮不出现」「写入后不刷新」「历史合并」等问题。
 * 运行在 node 环境：refreshAfterWrite 里的 window 事件派发被 try/catch 包裹，不影响断言。 */
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import { useAgentStore } from './agent'
import { api } from '@/lib/api'
import { usePlanStore } from './plan'

let captured: { onEvent?: (e: string, d: unknown) => void; onDone?: () => void } = {}
let sentBody: Record<string, unknown> | null = null
vi.mock('@/lib/api', () => ({
  api: { get: vi.fn(), post: vi.fn(), del: vi.fn() },
  postSSE: vi.fn((_path, body, handlers) => {
    captured = handlers
    sentBody = body as Record<string, unknown>
    return { abort: vi.fn() }
  }),
  ApiError: class extends Error {},
}))

const planLoad = vi.fn().mockResolvedValue(undefined)
vi.mock('./plan', () => ({
  usePlanStore: vi.fn(() => ({ load: planLoad })),
}))

const CTX = { scope: 'plan', trip_id: 't1', tab: 'trip-plan', path: '', selection: null, summary: '' }

beforeEach(() => {
  captured = {}
  sentBody = null
  planLoad.mockClear()
  setActivePinia(createPinia())
})

describe('handleEvent 写工具二次确认', () => {
  it('tool_call 一到达即把写工具置为 pending 并推入 pendingCalls（不等 done）', () => {
    const agent = useAgentStore()
    agent.send('把故宫加到第一天', CTX)
    captured.onEvent!('delta', { delta: '我来帮你加' })
    captured.onEvent!('tool_call', {
      toolCallId: 'c1', name: 'add_plan_item', arguments: { title: '故宫' },
      needConfirm: true, permission: 'plan:write',
    })
    expect(agent.pendingCalls).toHaveLength(1)
    expect(agent.pendingCalls[0].status).toBe('pending')
    expect(agent.pendingCalls[0].needConfirm).toBe(true)

    captured.onEvent!('done', {
      conversationId: 'conv-1', pendingConfirmation: true,
      toolCalls: [{ toolCallId: 'c1', name: 'add_plan_item', arguments: { title: '故宫' } }],
    })
    expect(agent.pendingCalls).toHaveLength(1)
    expect(agent.pendingCalls[0].status).toBe('pending')
  })

  it('done.pendingConfirmation 即便漏掉 tool_call 事件也能恢复 pending（幂等）', () => {
    const agent = useAgentStore()
    agent.send('加景点', CTX)
    // 模拟 tool_call 事件丢失，只有 done 到达
    captured.onEvent!('done', {
      conversationId: 'conv-1', pendingConfirmation: true,
      toolCalls: [{ toolCallId: 'c-lost', name: 'add_plan_item', arguments: { title: '故宫' } }],
    })
    expect(agent.pendingCalls).toHaveLength(1)
    expect(agent.pendingCalls[0].toolCallId).toBe('c-lost')
    expect(agent.pendingCalls[0].status).toBe('pending')
    expect(agent.pendingCalls[0].needConfirm).toBe(true)
  })

  it('pendingConfirmation done 到达即解除 streaming，确认按钮立即可点', () => {
    const agent = useAgentStore()
    agent.send('加景点', CTX)
    expect(agent.streaming).toBe(true)
    captured.onEvent!('tool_call', { toolCallId: 'c1', name: 'add_plan_item', arguments: {}, needConfirm: true })
    captured.onEvent!('done', { conversationId: 'conv-1', pendingConfirmation: true,
      toolCalls: [{ toolCallId: 'c1', name: 'add_plan_item', arguments: {} }] })
    // 不等 onDone：streaming 已归零，按钮不会因 busy 被禁用
    expect(agent.streaming).toBe(false)
    expect(agent.pendingCalls[0].status).toBe('pending')
  })

  it('确认回传后写工具完成，下一轮新写工具仍能再次进入 pending', () => {
    const agent = useAgentStore()
    agent.send('加景点', CTX)
    captured.onEvent!('tool_call', { toolCallId: 'c1', name: 'add_plan_item', arguments: { title: '故宫' }, needConfirm: true })
    captured.onEvent!('done', { conversationId: 'conv-1', pendingConfirmation: true,
      toolCalls: [{ toolCallId: 'c1', name: 'add_plan_item', arguments: {} }] })
    expect(agent.pendingCalls).toHaveLength(1)

    agent.confirm([...agent.pendingCalls], CTX)
    expect(agent.pendingCalls).toHaveLength(0)
    const first = agent.messages.flatMap((m) => m.toolCalls ?? []).find((c) => c.toolCallId === 'c1')
    expect(first?.status).toBe('running')

    captured.onEvent!('tool_call', { toolCallId: 'c1', name: 'add_plan_item', arguments: {}, needConfirm: false, confirmed: true })
    captured.onEvent!('tool_result', { toolCallId: 'c1', name: 'add_plan_item', result: { id: 'item-1' } })
    expect(first?.status).toBe('done')

    captured.onEvent!('tool_call', { toolCallId: 'c2', name: 'add_plan_item', arguments: { title: '天坛' }, needConfirm: true })
    captured.onEvent!('done', { conversationId: 'conv-1', pendingConfirmation: true,
      toolCalls: [{ toolCallId: 'c2', name: 'add_plan_item', arguments: {} }] })
    expect(agent.pendingCalls).toHaveLength(1)
    expect(agent.pendingCalls[0].toolCallId).toBe('c2')
    expect(agent.pendingCalls[0].status).toBe('pending')
  })
})

describe('破坏性操作确认与附件上传', () => {
  it('对外公开 / 批量修改确认时回传 confirm=yes，普通写工具与删除类都不添加该字段', () => {
    const agent = useAgentStore()
    agent.send('生成分享链接', CTX)
    captured.onEvent!('tool_call', {
      toolCallId: 'd1', name: 'create_share', arguments: { expires_days: 3 },
      needConfirm: true, destructive: true,
    })
    captured.onEvent!('done', { conversationId: 'conv-1', pendingConfirmation: true,
      toolCalls: [{ toolCallId: 'd1', name: 'create_share', arguments: { expires_days: 3 } }] })
    agent.confirm([...agent.pendingCalls], CTX)
    const calls = (sentBody?.confirmToolCalls ?? []) as { name: string; arguments: Record<string, unknown> }[]
    expect(calls[0].name).toBe('create_share')
    expect(calls[0].arguments.confirm).toBe('yes')

    const agent2 = useAgentStore()
    agent2.send('加故宫', CTX)
    captured.onEvent!('tool_call', {
      toolCallId: 'w1', name: 'add_plan_item', arguments: { title: '故宫' }, needConfirm: true,
    })
    captured.onEvent!('done', { conversationId: 'conv-2', pendingConfirmation: true,
      toolCalls: [{ toolCallId: 'w1', name: 'add_plan_item', arguments: { title: '故宫' } }] })
    agent2.confirm([...agent2.pendingCalls], CTX)
    const normal = (sentBody?.confirmToolCalls ?? []) as { name: string; arguments: Record<string, unknown> }[]
    expect(normal[0].arguments.confirm).toBeUndefined()
  })

  it('删除类工具只走通用确认，即便后端 old 版本标记也不会被前端强行加 yes', () => {
    const agent = useAgentStore()
    agent.send('删掉拙政园', CTX)
    captured.onEvent!('tool_call', {
      toolCallId: 'd2', name: 'delete_plan_item', arguments: { item_id: 'i1' },
      needConfirm: true, destructive: false,
    })
    captured.onEvent!('done', { conversationId: 'conv-1', pendingConfirmation: true,
      toolCalls: [{ toolCallId: 'd2', name: 'delete_plan_item', arguments: { item_id: 'i1' } }] })
    agent.confirm([...agent.pendingCalls], CTX)
    const calls = (sentBody?.confirmToolCalls ?? []) as { name: string; arguments: Record<string, unknown> }[]
    expect(calls[0].arguments.confirm).toBeUndefined()
  })

  it('把瞬间改为私有（destructive=false）同样不注入 confirm', () => {
    const agent = useAgentStore()
    agent.send('把这条瞬间改为私有', CTX)
    captured.onEvent!('tool_call', {
      toolCallId: 'm1', name: 'set_moment_public', arguments: { moment_id: 'x', is_public: false },
      needConfirm: true, destructive: false,
    })
    captured.onEvent!('done', { conversationId: 'conv-1', pendingConfirmation: true,
      toolCalls: [{ toolCallId: 'm1', name: 'set_moment_public', arguments: { moment_id: 'x', is_public: false } }] })
    agent.confirm([...agent.pendingCalls], CTX)
    const calls = (sentBody?.confirmToolCalls ?? []) as { name: string; arguments: Record<string, unknown> }[]
    expect(calls[0].arguments.confirm).toBeUndefined()
  })

  it('上传的附件随本轮消息发送，并在发送后清空', () => {
    const agent = useAgentStore()
    agent.addAttachment({ id: 'att-1', filename: 'sunset.jpg', mime: 'image/jpeg', size: 100 })
    agent.addAttachment({ id: 'att-1', filename: 'dup.jpg' })
    expect(agent.attachments).toHaveLength(1)

    agent.send('用这张图发一条瞬间', CTX)
    expect(sentBody?.attachments).toEqual([
      { id: 'att-1', filename: 'sunset.jpg', mime: 'image/jpeg', size: 100 },
    ])
    expect(agent.attachments).toHaveLength(0)

    agent.addAttachment({ id: 'att-2', filename: 'night.jpg' })
    agent.removeAttachment('att-2')
    expect(agent.attachments).toHaveLength(0)
  })
})

describe('写工具完成后刷新行程看板', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('add_plan_item 写完成后 debounce 重载 planStore', () => {
    const agent = useAgentStore()
    agent.send('加景点', CTX)
    captured.onEvent!('tool_call', { toolCallId: 'c1', name: 'add_plan_item', arguments: {}, needConfirm: true })
    captured.onEvent!('done', { conversationId: 'conv-1', pendingConfirmation: true,
      toolCalls: [{ toolCallId: 'c1', name: 'add_plan_item', arguments: {} }] })
    agent.confirm([...agent.pendingCalls], CTX)
    captured.onEvent!('tool_call', { toolCallId: 'c1', name: 'add_plan_item', arguments: {}, needConfirm: false, confirmed: true })
    captured.onEvent!('tool_result', { toolCallId: 'c1', name: 'add_plan_item', result: { id: 'item-1' } })

    // 250ms 内不重复请求（合并连续写完成）
    captured.onEvent!('tool_result', { toolCallId: 'c1', name: 'add_plan_item', result: { id: 'item-2' } })
    expect(planLoad).not.toHaveBeenCalled()
    vi.advanceTimersByTime(300)
    expect(planLoad).toHaveBeenCalledTimes(1)
    expect(planLoad).toHaveBeenCalledWith('t1')
  })

  it('只读工具完成不触发看板重载', () => {
    const agent = useAgentStore()
    agent.send('查天气', CTX)
    captured.onEvent!('tool_call', { toolCallId: 'r1', name: 'get_weather', arguments: {}, needConfirm: false })
    captured.onEvent!('tool_result', { toolCallId: 'r1', name: 'get_weather', result: { weather: '晴' } })
    vi.advanceTimersByTime(300)
    expect(planLoad).not.toHaveBeenCalled()
  })
})

describe('历史会话还原（openConversation）', () => {
  it('把 tool 结果行并入 toolCallId 匹配的卡片', async () => {
    const agent = useAgentStore()
    vi.mocked(api.get).mockResolvedValue([
      { id: 'u1', role: 'user', content: '加故宫', toolCalls: [] },
      { id: 'a1', role: 'assistant', content: '', toolCalls: [{ toolCallId: 'c1', name: 'add_plan_item', arguments: { title: '故宫' } }] },
      { id: 't1', role: 'tool', toolCallId: 'c1', toolResult: { id: 'item-1' }, content: '' },
    ])
    await agent.openConversation('conv-history', CTX)
    const call = agent.messages.flatMap((m) => m.toolCalls ?? []).find((c) => c.toolCallId === 'c1')
    expect(call).toBeDefined()
    expect(call?.result).toEqual({ id: 'item-1' })
    expect(call?.status).toBe('done')
    // tool 结果行不单独生成气泡
    expect(agent.messages).toHaveLength(2)
    expect(agent.conversationId).toBe('conv-history')
  })

  it('toolCallId 不匹配时按同名兜底并入（兼容旧数据空 id）', async () => {
    const agent = useAgentStore()
    vi.mocked(api.get).mockResolvedValue([
      { id: 'a1', role: 'assistant', content: '', toolCalls: [{ toolCallId: '', name: 'add_plan_item', arguments: { title: '故宫' } }] },
      { id: 't1', role: 'tool', toolCallId: 'real-gen-id', toolResult: { id: 'item-9' }, content: '', toolCalls: [{ name: 'add_plan_item' }] },
    ])
    await agent.openConversation('conv-old', CTX)
    const call = agent.messages.flatMap((m) => m.toolCalls ?? []).find((c) => c.name === 'add_plan_item')
    expect(call?.result).toEqual({ id: 'item-9' })
  })
})
