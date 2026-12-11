/**
 * aiChatSessionStore URL 上下文名称解析（INT-1936）：
 * `/ai-chat?report={id}` / `?task={id}` 的上下文名称改由真实接口解析——
 * 命中显真实名称；404 / 接口失败降级为「报告 #id」/「任务 #id」并标 failed；
 * 任何情况下都不回落到 infrastructure/mock/ai-chat-mock 的演示名。
 */
import { waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { ChatMessage } from '@/domain/models/aiChat'
import { AI_CHAT_STORAGE_KEYS } from '@/domain/models/aiChat'
import { ApiError } from '@/infrastructure/api/api-error'
import { aiChatPrefs } from '@/infrastructure/storage/aiChatPrefs'
import { setLocalChatRunActive } from '@/infrastructure/storage/ai-chat-tab-sync'
import { useAiChatSession } from '@/infrastructure/stores/aiChatSessionStore'

const fetchReportDetailMock = vi.hoisted(() => vi.fn())
const fetchTaskDetailMock = vi.hoisted(() => vi.fn())

vi.mock('@/infrastructure/api/reports-api', () => ({
  fetchReportDetail: fetchReportDetailMock,
}))

vi.mock('@/infrastructure/api/tasks-list-api', () => ({
  fetchTaskDetail: fetchTaskDetailMock,
}))

function resetStore(): void {
  useAiChatSession.setState({
    config: { providerId: undefined, modelId: undefined },
    messages: [],
    agentSessionId: null,
    agentRunId: null,
    conversationLoading: false,
    appliedContextKey: undefined,
    contextStatus: 'idle',
  })
  window.localStorage.clear()
}

describe('aiChatSessionStore URL 上下文（INT-1936 真实接口解析）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    resetStore()
  })

  it('报告 id 命中：先用降级名绑定，接口回来后换真实报告名与类型', async () => {
    fetchReportDetailMock.mockResolvedValue({
      id: 567,
      name: '对比报告_20261023211734',
      type: 'comparison',
    })

    useAiChatSession.getState().applyInitialContext({ report: '567' })

    // 同步阶段：id 已绑定、名称为编号占位，状态 loading（页面不闪空）
    expect(useAiChatSession.getState().config.reportContextId).toBe('567')
    expect(useAiChatSession.getState().config.reportContextLabel).toBe('报告 #567')
    expect(useAiChatSession.getState().contextStatus).toBe('loading')

    await waitFor(() => {
      expect(useAiChatSession.getState().contextStatus).toBe('resolved')
    })
    expect(fetchReportDetailMock).toHaveBeenCalledWith(567)
    expect(useAiChatSession.getState().config.reportContextLabel).toBe(
      '对比报告_20261023211734'
    )
    expect(useAiChatSession.getState().config.reportContextType).toBe('comparison')
  })

  it('任务 id 命中：走 GET /tasks/{id} 取任务名，类型固定 task_context', async () => {
    fetchTaskDetailMock.mockResolvedValue({ id: 658, name: '接线测试_INT1716_AUDIT_B' })

    useAiChatSession.getState().applyInitialContext({ task: '658' })

    expect(useAiChatSession.getState().config.reportContextLabel).toBe('任务 #658')
    await waitFor(() => {
      expect(useAiChatSession.getState().contextStatus).toBe('resolved')
    })
    expect(fetchTaskDetailMock).toHaveBeenCalledWith(658)
    expect(useAiChatSession.getState().config.reportContextLabel).toBe(
      '接线测试_INT1716_AUDIT_B'
    )
    expect(useAiChatSession.getState().config.reportContextType).toBe('task_context')
    expect(fetchReportDetailMock).not.toHaveBeenCalled()
  })

  it('报告 id 未命中（404）：保留「报告 #999999」并标 failed，无 mock 演示名', async () => {
    fetchReportDetailMock.mockRejectedValue(new ApiError({ httpStatus: 404 }))

    useAiChatSession.getState().applyInitialContext({ report: '999999' })

    await waitFor(() => {
      expect(useAiChatSession.getState().contextStatus).toBe('failed')
    })
    const { config } = useAiChatSession.getState()
    expect(config.reportContextId).toBe('999999')
    expect(config.reportContextLabel).toBe('报告 #999999')
    // 旧实现会从 MOCK_REPORTS 命中演示名（T320 等）；此处不得出现任何演示名
    expect(config.reportContextLabel).not.toContain('T320')
  })

  it('接口失败（网络 / 无权限）：同样降级编号名并标 failed，不清空上下文', async () => {
    fetchReportDetailMock.mockRejectedValue(new ApiError({ isNetworkError: true }))

    useAiChatSession.getState().applyInitialContext({ report: '567' })

    await waitFor(() => {
      expect(useAiChatSession.getState().contextStatus).toBe('failed')
    })
    const { config } = useAiChatSession.getState()
    expect(config.reportContextId).toBe('567')
    expect(config.reportContextLabel).toBe('报告 #567')
  })

  it('慢响应回来时上下文已切换：丢弃旧报告名，不覆盖当前会话', async () => {
    let resolveFirst: ((value: unknown) => void) | undefined
    fetchReportDetailMock
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveFirst = resolve
          })
      )
      .mockResolvedValueOnce({ id: 568, name: '第二份报告', type: 'task' })

    useAiChatSession.getState().applyInitialContext({ report: '567' })
    useAiChatSession.getState().applyInitialContext({ report: '568' })

    await waitFor(() => {
      expect(useAiChatSession.getState().config.reportContextLabel).toBe('第二份报告')
    })

    resolveFirst?.({ id: 567, name: '第一份报告', type: 'task' })
    await Promise.resolve()

    expect(useAiChatSession.getState().config.reportContextId).toBe('568')
    expect(useAiChatSession.getState().config.reportContextLabel).toBe('第二份报告')
  })

  it('换上下文时保留用户已选的供应商 / 模型', async () => {
    fetchReportDetailMock.mockResolvedValue({ id: 567, name: '对比报告', type: 'comparison' })
    // 用户先在页面上选过供应商/模型（store 订阅即时落 localStorage）
    useAiChatSession.setState((state) => ({
      config: { ...state.config, providerId: 'p1', modelId: 'm1' },
    }))

    useAiChatSession.getState().applyInitialContext({ report: '567' })

    await waitFor(() => {
      expect(useAiChatSession.getState().contextStatus).toBe('resolved')
    })
    const { config } = useAiChatSession.getState()
    expect(config.providerId).toBe('p1')
    expect(config.modelId).toBe('m1')
    expect(config.reportContextId).toBe('567')
  })
})

describe('aiChatSessionStore 「沉淀为 Skill」建议忽略（INT-2584）', () => {
  const suggestion = {
    suggestedName: 'platform-contract-tool-search',
    description: '基于本次 run 的执行流程沉淀的 Skill 草案',
    toolsUsed: ['platform_contract', 'tool_search'],
    created: false,
    requiresConfirmation: true,
  } as const

  /** 带建议的 assistant 气泡 */
  function suggestedMessage(key: string): ChatMessage {
    return {
      key,
      from: 'assistant',
      versions: [{ id: `${key}-v1`, content: '已整理本次流程。' }],
      status: 'complete',
      skillSuggestion: { ...suggestion, toolsUsed: [...suggestion.toolsUsed] },
    }
  }

  beforeEach(() => {
    resetStore()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('只清该条消息的建议：卡片消失，正文与其他消息不动', () => {
    const target = suggestedMessage('m1')
    const other = suggestedMessage('m2')
    const userMessage: ChatMessage = {
      key: 'u1',
      from: 'user',
      versions: [{ id: 'u1-v1', content: '把导出流程沉淀成 Skill' }],
      status: 'complete',
    }
    useAiChatSession.setState({ messages: [userMessage, target, other] })

    useAiChatSession.getState().dismissSkillSuggestion('m1')

    const [user, dismissed, untouched] = useAiChatSession.getState().messages
    expect(dismissed.key).toBe('m1')
    expect(dismissed.skillSuggestion).toBeUndefined()
    // 页面其他内容（正文 / 另一条消息 / 用户消息）保持不变
    expect(dismissed.versions).toEqual(target.versions)
    expect(dismissed.status).toBe('complete')
    expect(untouched.skillSuggestion).toEqual(other.skillSuggestion)
    expect(user).toBe(userMessage)
  })

  it('重复忽略 / 消息没有建议时是 no-op（不重写消息数组、不触发持久化）', () => {
    useAiChatSession.setState({ messages: [suggestedMessage('m1')] })
    useAiChatSession.getState().dismissSkillSuggestion('m1')
    const afterFirst = useAiChatSession.getState().messages

    useAiChatSession.getState().dismissSkillSuggestion('m1')
    useAiChatSession.getState().dismissSkillSuggestion('missing')

    expect(useAiChatSession.getState().messages).toBe(afterFirst)
  })

  it('忽略随既有消息持久化：刷新（重新载入）后该消息回到无卡片状态', async () => {
    vi.useFakeTimers()
    useAiChatSession.setState({ messages: [suggestedMessage('m1')] })

    useAiChatSession.getState().dismissSkillSuggestion('m1')
    await vi.advanceTimersByTimeAsync(600)

    const restored = await aiChatPrefs.loadMessages()
    expect(restored).toHaveLength(1)
    expect(restored?.[0]?.skillSuggestion).toBeUndefined()
  })
})

describe('aiChatSessionStore 消息落盘时机（INT-2665 删除后立即可刷新）', () => {
  const userMessage: ChatMessage = {
    key: 'u1',
    messageId: 'user:r-1',
    from: 'user',
    versions: [{ id: 'u1-v1', content: '删掉我' }],
    status: 'complete',
  }
  const reply: ChatMessage = {
    key: 'a1',
    messageId: 'm-1',
    from: 'assistant',
    versions: [{ id: 'a1-v1', content: '收到' }],
    status: 'complete',
  }

  beforeEach(() => {
    resetStore()
  })

  it('删除消息后立即落盘：不必等 500ms 防抖，刷新重载的存档不含被删消息', async () => {
    useAiChatSession.setState({ messages: [userMessage, reply] })

    useAiChatSession
      .getState()
      .updateMessages((prev) => prev.filter((item) => item.key !== 'u1'))

    // 防抖窗口内读存档：已是删除后的列表（服务端早已隐藏该消息，旧存档会把它复活）
    await vi.waitFor(async () => {
      const persisted = await aiChatPrefs.loadMessages()
      expect(persisted?.map((item) => item.key)).toEqual(['a1'])
    })
  })

  it('新增消息仍走 500ms 防抖：未到窗口不落盘（防抖策略不变）', async () => {
    vi.useFakeTimers()
    useAiChatSession.setState({ messages: [userMessage] })

    // 未到防抖窗口：新消息不在存档里（可能存在上一次清空留下的空快照）
    expect((await aiChatPrefs.loadMessages())?.map((item) => item.key) ?? []).not
      .toContain('u1')
    // 防抖到点后落盘（IndexedDB 写是异步的，推进定时器同时冲刷微任务）
    await vi.advanceTimersByTimeAsync(600)
    expect((await aiChatPrefs.loadMessages())?.map((item) => item.key)).toEqual([
      'u1',
    ])
  })

  it('页面隐藏（pagehide）冲刷待写消息：防抖窗口内关标签页 / 刷新不丢最新列表', async () => {
    useAiChatSession.setState({ messages: [reply] })

    expect((await aiChatPrefs.loadMessages())?.map((item) => item.key) ?? []).not
      .toContain('a1')
    window.dispatchEvent(new Event('pagehide'))

    await vi.waitFor(async () => {
      const persisted = await aiChatPrefs.loadMessages()
      expect(persisted?.map((item) => item.key)).toEqual(['a1'])
    })
  })
})

describe('aiChatSessionStore 多窗口（同一会话互相看到，旧快照不夺写）', () => {
  const remoteReply: ChatMessage = {
    key: 'remote-a1',
    from: 'assistant',
    versions: [{ id: 'remote-a1-v1', content: '另一窗口的回答' }],
    status: 'complete',
  }
  const localReply: ChatMessage = {
    key: 'local-a1',
    from: 'assistant',
    versions: [{ id: 'local-a1-v1', content: '本窗口的回答' }],
    status: 'complete',
  }

  /** 模拟其他标签页的会话快照写入并广播 */
  function broadcast(event: Record<string, unknown>): void {
    window.dispatchEvent(
      new StorageEvent('storage', {
        key: AI_CHAT_STORAGE_KEYS.tabEvent,
        newValue: JSON.stringify({ ...event, nonce: Date.now() }),
      })
    )
  }

  beforeEach(() => {
    setLocalChatRunActive(false)
    useAiChatSession.setState({
      agentSessionId: null,
      agentRunId: null,
      messages: [],
    })
    window.localStorage.clear()
  })

  afterEach(() => {
    setLocalChatRunActive(false)
    vi.useRealTimers()
  })

  it('另一窗口更新同一会话：本页跟随显示新快照（不判失败、不覆盖）', async () => {
    await useAiChatSession.getState().switchSession('s-1')
    const savedAt = await aiChatPrefs.saveConversation('s-1', [remoteReply])

    broadcast({ type: 'conversation', sessionId: 's-1', savedAt })

    await vi.waitFor(() => {
      expect(useAiChatSession.getState().messages.map((item) => item.key)).toEqual([
        'remote-a1',
      ])
    })
    expect(
      (await aiChatPrefs.loadConversation('s-1'))?.messages[0]?.status
    ).toBe('complete')
  })

  it('本页有在办 run 时以本页为准：不采用另一窗口的快照', async () => {
    await useAiChatSession.getState().switchSession('s-1')
    setLocalChatRunActive(true)
    const savedAt = await aiChatPrefs.saveConversation('s-1', [remoteReply])

    broadcast({ type: 'conversation', sessionId: 's-1', savedAt })

    expect(useAiChatSession.getState().messages).toEqual([])
  })

  it('被动标签页不拿旧列表覆盖其他窗口已写入的新快照（写入栅栏）', async () => {
    vi.useFakeTimers()
    await useAiChatSession.getState().switchSession('s-1')
    await aiChatPrefs.saveConversation('s-1', [remoteReply])

    // 本页仍是旧列表，新增一条后触发的防抖写不得把远端更新的快照覆盖掉
    useAiChatSession.setState({ messages: [localReply] })
    await vi.advanceTimersByTimeAsync(600)

    expect(
      (await aiChatPrefs.loadConversation('s-1'))?.messages.map(
        (item) => item.key
      )
    ).toEqual(['remote-a1'])
  })

  it('切换历史会话不清空刚离开会话的本地快照，切回还能看到', async () => {
    vi.useFakeTimers()
    await useAiChatSession.getState().switchSession('s-1')
    useAiChatSession.setState({ messages: [localReply] })
    await vi.advanceTimersByTimeAsync(600)

    await useAiChatSession.getState().switchSession('s-2')
    expect(
      (await aiChatPrefs.loadConversation('s-1'))?.messages.map(
        (item) => item.key
      )
    ).toEqual(['local-a1'])

    await useAiChatSession.getState().switchSession('s-1')
    expect(useAiChatSession.getState().messages.map((item) => item.key)).toEqual([
      'local-a1',
    ])
  })
})
