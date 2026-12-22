/**
 * Agent run 事件 → 消息补丁纯函数（从 agent-run-store.ts 拆出）回归锁。
 */
import { describe, expect, it } from 'vitest'

import {
  AGENT_AUTO_COPY,
  AGENT_ERROR_COPY,
  AGENT_EVENT_TYPE,
  AGENT_RUN_STATUS,
  type AgentRunFinishedEvent,
  type AgentToolCallEvent,
  type AgentToolResultEvent,
} from '@/domain/models/agent'
import { CHAT_MESSAGE_STATUS, type ChatMessage } from '@/domain/models/aiChat'
import type { StudioExportArtifact } from '@/domain/models/report-studio'
import { AGENT_PROVIDER_NOT_CONFIGURED_CODE } from '@/domain/models/agentProvider'

import {
  applyCircuitBreakPatch,
  applyPausedPatch,
  applyRunFinishedPatch,
  applyToolCallPatch,
  applyToolResultPatch,
  buildIdempotencyKey,
  buildLoadingMessage,
  buildSessionTitle,
  isAutoPausePlaceholderContent,
  toRestoredMessages,
  toTerminalPatch,
} from '../agent-run-store-patches'

const base = {
  runId: 'run-1',
  sequence: 1,
  timestamp: '2026-01-01T00:00:00',
}

function message(patch: Partial<ChatMessage> = {}): ChatMessage {
  return {
    key: 'm1',
    from: 'assistant',
    versions: [{ id: 'm1-v1', content: 'hello' }],
    startedAt: 1000,
    status: CHAT_MESSAGE_STATUS.STREAMING,
    ...patch,
  }
}

describe('纯格式化辅助', () => {
  it('buildSessionTitle 压空白并按上限截断', () => {
    expect(buildSessionTitle('  你好   世界  ')).toBe('你好 世界')
    const long = 'a'.repeat(40)
    expect(buildSessionTitle(long)).toBe(`${'a'.repeat(32)}…`)
  })

  it('buildIdempotencyKey 返回非空唯一串', () => {
    const a = buildIdempotencyKey()
    const b = buildIdempotencyKey()
    expect(a.length).toBeGreaterThan(0)
    expect(a).not.toBe(b)
  })

  it('buildLoadingMessage 生成 LOADING 占位', () => {
    const msg = buildLoadingMessage('k1')
    expect(msg.key).toBe('k1')
    expect(msg.from).toBe('assistant')
    expect(msg.status).toBe(CHAT_MESSAGE_STATUS.LOADING)
    expect(msg.versions[0].content).toBe('')
  })

  it('toTerminalPatch 保留正文并写终态字段', () => {
    const patch = toTerminalPatch(AGENT_RUN_STATUS.SUCCEEDED, 1000, 1500)
    expect(patch).toEqual({
      status: CHAT_MESSAGE_STATUS.COMPLETE,
      runStatus: AGENT_RUN_STATUS.SUCCEEDED,
      completedAt: 1500,
      durationMs: 500,
      isReasoningStreaming: false,
    })
  })

  it('toRestoredMessages 过滤空消息并把产物挂到最后一条回答', () => {
    const artifact = {
      exportId: 'e1',
      docId: null,
      reportId: null,
      version: null,
      format: null,
      theme: null,
      status: 'SUCCEEDED',
      progress: null,
      error: null,
      downloadRef: null,
    } as unknown as StudioExportArtifact
    const restored = toRestoredMessages(
      [
        { id: '1', role: 'user', content: 'hi' },
        { id: '2', role: 'assistant', content: '   ' },
        { id: '3', role: 'assistant', content: 'ok' },
        { id: '4', role: 'system', content: 'ignored' },
      ],
      [artifact]
    )
    expect(restored.map((m) => m.key)).toEqual(['restored-1', 'restored-3'])
    expect(restored[1].exportArtifacts).toEqual([artifact])
  })

  it('isAutoPausePlaceholderContent 识别空值与暂停占位文案', () => {
    expect(isAutoPausePlaceholderContent(undefined)).toBe(true)
    expect(isAutoPausePlaceholderContent('')).toBe(true)
    expect(isAutoPausePlaceholderContent(AGENT_AUTO_COPY.phasePendingResume)).toBe(true)
    expect(isAutoPausePlaceholderContent('真实正文')).toBe(false)
  })
})

describe('applyToolCallPatch / applyToolResultPatch', () => {
  it('TOOL_CALL 追加并按 id 覆盖', () => {
    const event = {
      ...base,
      type: AGENT_EVENT_TYPE.TOOL_CALL,
      toolCallId: 'tc1',
      tool: 'task_query',
      risk: 'READ',
      summary: 'list',
    } as AgentToolCallEvent
    const first = applyToolCallPatch(message(), event)
    expect(first.toolCalls).toHaveLength(1)
    expect(first.toolCalls?.[0]).toMatchObject({ id: 'tc1', status: 'running', label: 'task_query' })

    const second = applyToolCallPatch(first, { ...event, summary: 'detail' })
    expect(second.toolCalls).toHaveLength(1)
    expect(second.toolCalls?.[0].summary).toBe('detail')
  })

  it('TOOL_RESULT 更新状态与错误码，保留原 summary', () => {
    const withCall = applyToolCallPatch(message(), {
      ...base,
      type: AGENT_EVENT_TYPE.TOOL_CALL,
      toolCallId: 'tc1',
      tool: 'task_query',
      risk: 'READ',
      summary: 'old',
    } as AgentToolCallEvent)
    const result = {
      ...base,
      type: AGENT_EVENT_TYPE.TOOL_RESULT,
      toolCallId: 'tc1',
      status: 'FAILED',
      errorCode: 'E1',
    } as AgentToolResultEvent
    const next = applyToolResultPatch(withCall, result)
    expect(next.toolCalls?.[0]).toMatchObject({
      status: 'error',
      summary: 'old',
      errorCode: 'E1',
    })
  })
})

describe('终态与暂停补丁', () => {
  const finished = {
    ...base,
    type: AGENT_EVENT_TYPE.RUN_FINISHED,
    status: AGENT_RUN_STATUS.CANCELLED,
  } as AgentRunFinishedEvent

  it('空正文按终态文案填充；已有正文保留', () => {
    const empty = message({ versions: [{ id: 'm1-v1', content: '' }] })
    const filled = applyRunFinishedPatch(empty, finished, {
      now: 2000,
      hasContent: false,
      providerMissing: false,
      autoTerminalText: null,
    })
    expect(filled.versions[0].content).toBe(AGENT_ERROR_COPY.cancelled)
    expect(filled.runStatus).toBe(AGENT_RUN_STATUS.CANCELLED)

    const kept = applyRunFinishedPatch(message(), finished, {
      now: 2000,
      hasContent: true,
      providerMissing: false,
      autoTerminalText: null,
    })
    expect(kept.versions[0].content).toBe('hello')
  })

  it('无可用供应商时落配置引导错误态', () => {
    const next = applyRunFinishedPatch(message(), finished, {
      now: 2000,
      hasContent: true,
      providerMissing: true,
      autoTerminalText: null,
    })
    expect(next.status).toBe(CHAT_MESSAGE_STATUS.ERROR)
    expect(next.errorCode).toBe(AGENT_PROVIDER_NOT_CONFIGURED_CODE)
  })

  it('Auto 终态文案优先于通用失败文案', () => {
    const next = applyRunFinishedPatch(
      message({ versions: [{ id: 'm1-v1', content: '' }] }),
      { ...finished, status: AGENT_RUN_STATUS.BUDGET_EXCEEDED } as AgentRunFinishedEvent,
      { now: 2000, hasContent: false, providerMissing: false, autoTerminalText: '预算已用尽' }
    )
    expect(next.versions[0].content).toBe('预算已用尽')
  })

  it('熔断补丁保留已有正文，空正文落熔断文案', () => {
    const kept = applyCircuitBreakPatch(message(), { now: 2000, hasContent: true })
    expect(kept.versions[0].content).toBe('hello')
    expect(kept.runStatus).toBe(AGENT_RUN_STATUS.FAILED)

    const filled = applyCircuitBreakPatch(
      message({ versions: [{ id: 'm1-v1', content: '' }] }),
      { now: 2000, hasContent: false }
    )
    expect(filled.versions[0].content.length).toBeGreaterThan(0)
  })

  it('RUN_PAUSED 只收口进行中的气泡，并填充暂停占位文案', () => {
    const paused = applyPausedPatch(
      message({ versions: [{ id: 'm1-v1', content: '' }] }),
      2000
    )
    expect(paused.status).toBe(CHAT_MESSAGE_STATUS.COMPLETE)
    expect(paused.versions[0].content).toBe(AGENT_AUTO_COPY.phasePendingResume)

    const done = message({ status: CHAT_MESSAGE_STATUS.COMPLETE })
    expect(applyPausedPatch(done, 2000)).toBe(done)
  })
})
