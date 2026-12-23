/**
 * Agent run 事件 → 消息补丁的纯函数（从 agent-run-store.ts 拆出，行为不变）。
 * 不读写 store / 闭包状态，仅依据入参与事件载荷计算新的消息对象。
 */
import {
  AGENT_AUTO_COPY,
  AGENT_ERROR_COPY,
  AGENT_TOOL_LABELS,
  AGENT_RUN_STATUS,
  agentFailureText,
  type AgentRunStatus,
  type AgentSessionMessage,
  type AgentToolCallEvent,
  type AgentToolResultEvent,
  type AgentRunFinishedEvent,
} from '@/domain/models/agent'
import { autoTerminalMessageText } from '../auto-progress'
import {
  CHAT_MESSAGE_STATUS,
  type ChatMessage,
  type ChatMessageStatus,
} from '@/domain/models/aiChat'
import type { StudioExportArtifact } from '@/domain/models/report-studio'
import { AGENT_PROVIDER_NOT_CONFIGURED_CODE } from '@/domain/models/agentProvider'

/** 会话标题取首条消息前若干字符（后端缺省时也可自行生成，便于会话列表识别） */
export const SESSION_TITLE_MAX_LENGTH = 32

/** 消息补丁时用于判定的「进行中」状态集合（刷新中断的悬挂气泡据它定位） */
export const IN_FLIGHT_MESSAGE_STATUSES: ReadonlySet<ChatMessageStatus> = new Set([
  CHAT_MESSAGE_STATUS.LOADING,
  CHAT_MESSAGE_STATUS.STREAMING,
])

export function buildSessionTitle(text: string): string {
  const normalized = text.trim().replace(/\s+/g, ' ')
  if (normalized.length <= SESSION_TITLE_MAX_LENGTH) return normalized
  return `${normalized.slice(0, SESSION_TITLE_MAX_LENGTH)}…`
}

/** 幂等键（§9.2）：同一轮发送的重试复用同一键，避免后端重复执行写操作 */
export function buildIdempotencyKey(): string {
  const cryptoApi = globalThis.crypto as Crypto | undefined
  if (cryptoApi && typeof cryptoApi.randomUUID === 'function') {
    return cryptoApi.randomUUID()
  }
  return `agent-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

export function buildLoadingMessage(key: string): ChatMessage {
  const now = Date.now()
  return {
    key,
    from: 'assistant',
    versions: [{ id: `${key}-v1`, content: '' }],
    createdAt: now,
    startedAt: now,
    status: CHAT_MESSAGE_STATUS.LOADING,
  }
}

/** run 终态 → 消息状态补丁（保留已生成正文，仅标终态徽标） */
export function toTerminalPatch(
  status: AgentRunStatus,
  startedAt: number | undefined,
  now: number
): Partial<ChatMessage> {
  return {
    status: CHAT_MESSAGE_STATUS.COMPLETE,
    runStatus: status,
    completedAt: now,
    durationMs: startedAt ? now - startedAt : 0,
    isReasoningStreaming: false,
  }
}

/** 服务端会话历史 → 对话消息（仅在本地消息为空时回填；role 只认 user / assistant） */
export function toRestoredMessages(
  messages: AgentSessionMessage[],
  artifacts: StudioExportArtifact[] = []
): ChatMessage[] {
  const restored: ChatMessage[] = messages
    .filter(
      (message) =>
        (message.role === 'user' || message.role === 'assistant') &&
        message.content.trim() !== ''
    )
    .map((message, index) => ({
      key: `restored-${message.id ?? index}`,
      messageId: message.id,
      from: message.role === 'user' ? ('user' as const) : ('assistant' as const),
      versions: [
        { id: `restored-${message.id ?? index}-v1`, content: message.content },
      ],
      status: CHAT_MESSAGE_STATUS.COMPLETE,
    }))
  // 服务端历史不含 toolCalls / 导出产物：把本地产物索引补到最后一条回答上，
  // 否则刷新后对话文字还在、产物卡消失（用户无法再下载/预览）。
  if (artifacts.length > 0) {
    for (let index = restored.length - 1; index >= 0; index -= 1) {
      if (restored[index].from === 'assistant') {
        restored[index] = { ...restored[index], exportArtifacts: artifacts }
        break
      }
    }
  }
  return restored
}

/**
 * Auto 暂停期间的占位正文（INT-2477 代码审计 P2）：继续 / 终态收口只替换这些，
 * 已流式产出的正文一律保留，终态由 `runStatus` 徽标与进度面板表达。
 */
export const AUTO_PAUSE_PLACEHOLDER_CONTENT: ReadonlySet<string> = new Set([
  AGENT_AUTO_COPY.phasePendingResume,
  AGENT_AUTO_COPY.restoredPaused,
  AGENT_AUTO_COPY.restoredResuming,
])

/** 气泡正文是否为空或暂停占位（空正文同样可被占位 / 终态文案填充） */
export function isAutoPausePlaceholderContent(content: string | undefined): boolean {
  return (
    content === undefined ||
    content === '' ||
    AUTO_PAUSE_PLACEHOLDER_CONTENT.has(content)
  )
}

/** TOOL_CALL 事件 → 消息工具调用列表补丁（同 id 覆盖，否则追加） */
export function applyToolCallPatch(
  message: ChatMessage,
  event: AgentToolCallEvent
): ChatMessage {
  const existing = message.toolCalls ?? []
  const call = {
    id: event.toolCallId,
    tool: event.tool,
    label: AGENT_TOOL_LABELS[event.tool] ?? event.tool,
    status: 'running' as const,
    summary: event.summary,
    risk: event.risk,
  }
  const next = existing.some((item) => item.id === call.id)
    ? existing.map((item) => (item.id === call.id ? { ...item, ...call } : item))
    : [...existing, call]
  return { ...message, toolCalls: next }
}

/** TOOL_RESULT 事件 → 消息工具调用状态补丁 */
export function applyToolResultPatch(
  message: ChatMessage,
  event: AgentToolResultEvent
): ChatMessage {
  return {
    ...message,
    toolCalls: (message.toolCalls ?? []).map((call) =>
      call.id === event.toolCallId
        ? {
            ...call,
            status:
              event.status === 'SUCCEEDED'
                ? ('completed' as const)
                : ('error' as const),
            summary: event.summary ?? call.summary,
            errorCode: event.errorCode,
            sourceRefs: event.sourceRefs ?? call.sourceRefs,
            exportArtifact: event.exportArtifact ?? call.exportArtifact,
            studioFocus: event.studioFocus ?? call.studioFocus,
          }
        : call
    ),
  }
}

/** RUN_FINISHED 事件 → 消息终态补丁（保留已有正文；空正文按终态口径填充） */
export function applyRunFinishedPatch(
  message: ChatMessage,
  event: AgentRunFinishedEvent,
  options: {
    now: number
    hasContent: boolean
    providerMissing: boolean
    autoTerminalText: string | null
  }
): ChatMessage {
  const terminal = toTerminalPatch(event.status, message.startedAt, options.now)
  const withGuidance: Partial<ChatMessage> = options.providerMissing
    ? {
        ...terminal,
        status: CHAT_MESSAGE_STATUS.ERROR,
        errorCode: AGENT_PROVIDER_NOT_CONFIGURED_CODE,
      }
    : terminal
  if (options.hasContent) {
    return { ...message, ...withGuidance }
  }
  return {
    ...message,
    ...withGuidance,
    versions: [
      {
        id: message.versions[0]?.id ?? `${message.key}-v1`,
        content:
          options.autoTerminalText ??
          (event.status === AGENT_RUN_STATUS.CANCELLED
            ? AGENT_ERROR_COPY.cancelled
            : agentFailureText(event.error)),
      },
    ],
  }
}

/** ERROR 事件（Auto 熔断）→ 消息终态补丁 */
export function applyCircuitBreakPatch(
  message: ChatMessage,
  options: { now: number; hasContent: boolean }
): ChatMessage {
  const terminal: ChatMessage = {
    ...message,
    status: CHAT_MESSAGE_STATUS.COMPLETE,
    runStatus: AGENT_RUN_STATUS.FAILED,
    isReasoningStreaming: false,
    completedAt: options.now,
    durationMs: message.startedAt ? options.now - message.startedAt : 0,
  }
  if (options.hasContent) {
    return terminal
  }
  return {
    ...terminal,
    versions: [
      {
        id: message.versions[0]?.id ?? `${message.key}-v1`,
        content:
          autoTerminalMessageText('circuit_break') ?? AGENT_ERROR_COPY.runFailed,
      },
    ],
  }
}

/** RUN_PAUSED 事件 → 在途气泡收口（仅 LOADING / STREAMING 才改） */
export function applyPausedPatch(message: ChatMessage, now: number): ChatMessage {
  if (
    message.status !== CHAT_MESSAGE_STATUS.LOADING &&
    message.status !== CHAT_MESSAGE_STATUS.STREAMING
  ) {
    return message
  }
  return {
    ...message,
    status: CHAT_MESSAGE_STATUS.COMPLETE,
    isReasoningStreaming: false,
    completedAt: now,
    durationMs: message.startedAt ? now - message.startedAt : 0,
    versions: [
      {
        id: message.versions[0]?.id ?? `${message.key}-v1`,
        content:
          message.versions[0]?.content || AGENT_AUTO_COPY.phasePendingResume,
      },
    ],
  }
}
