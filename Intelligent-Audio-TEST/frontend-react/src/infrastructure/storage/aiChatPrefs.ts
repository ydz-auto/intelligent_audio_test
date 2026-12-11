/**
 * AI 对话本地持久化（infrastructure 层；08_AI对话页.md §3.7）。
 *
 * 消息快照按「一条会话一条记录」存 IndexedDB（见 ai-chat-db.ts，照 newAPI ai-chat 口径）；
 * localStorage 只留 config / providers / 当前会话 id / 产物索引这些 UI 偏好与索引，
 * 不再有「一份全局消息大 JSON」。2026-10-17 新口径：parameter-enabled 键废弃
 * （模型参数六项注册表整块移除），providers 为用户自管 LLM 供应商清单（§3.11，Demo 态）。
 */
import type {
  ChatConfig,
  ChatMessage,
  LlmProvider,
} from '@/domain/models/aiChat'
import {
  AI_CHAT_DRAFT_SESSION_KEY,
  AI_CHAT_STORAGE_KEYS,
  CHAT_MESSAGE_STATUS,
} from '@/domain/models/aiChat'
import type { StudioExportArtifact } from '@/domain/models/report-studio'

import {
  deleteStoredConversation,
  readStoredConversation,
  writeStoredConversation,
  type StoredConversation,
} from './ai-chat-db'
import {
  publishAiChatCrossTabEvent,
  subscribeAiChatCrossTabEvents,
  type AiChatCrossTabEvent,
} from './ai-chat-tab-sync'

export type { StoredConversation } from './ai-chat-db'

const STORAGE_VERSION = 1
export const MAX_STORED_MESSAGES = 100
export const MAX_STORED_MESSAGES_BYTES = 1024 * 1024 // 1MB
export const MAX_LOADED_MESSAGES_CHARS = 120_000
export const MAX_LOADED_MESSAGE_CHARS = 40_000
/** 每个会话保留的产物卡数量 / 保留的会话数（产物索引很小，但不能无限长） */
export const MAX_STORED_ARTIFACTS = 20
const MAX_ARTIFACT_SESSIONS = 10
/** sanitize 截断后缀（照 newAPI） */
const TRUNCATION_SUFFIX = '\n\n[...]'

type StorageEnvelope<T> = { version: number; data: T }

/** 产物索引：服务端 session id → 最近导出产物（按时间追加，去重由上层负责） */
type StoredArtifacts = Record<string, StudioExportArtifact[]>

/** 平台 Agent 会话存档（INT-2507）：服务端会话 id 与最近 run id，随会话一起持久化 */
export type StoredAgentSession = {
  sessionId: string
  runId?: string | null
}

function readEnvelope<T>(key: string): T | null {
  try {
    const raw = window.localStorage.getItem(key)
    if (!raw) return null
    const parsed = JSON.parse(raw) as StorageEnvelope<T>
    if (parsed.version !== STORAGE_VERSION) return null
    return parsed.data
  } catch {
    return null
  }
}

/** 写入成功返回 true（容量超限等失败返回 false，供调用方判断是否更新 savedAt） */
function writeEnvelope<T>(key: string, data: T): boolean {
  try {
    const envelope: StorageEnvelope<T> = { version: STORAGE_VERSION, data }
    window.localStorage.setItem(key, JSON.stringify(envelope))
    return true
  } catch {
    // 容量超限时静默丢弃（与 newAPI 同策略）
    return false
  }
}

/** 会话记录 key：服务端会话 id 或草稿会话（draft） */
function conversationRecordKey(sessionId: string | null): string {
  return sessionId ?? AI_CHAT_DRAFT_SESSION_KEY
}

/**
 * 落盘 / 读入时把在办消息收敛为 complete（照 newAPI ai-chat saveConversation 口径）：
 * 任何窗口（含刷新后的本页）读到的是「已完成的半截回答」，不会被 restore 的
 * reconcileInterruptedMessage 误判成「事件流中断」；在办状态只留在正在跑的那个标签页内存里。
 */
function normalizeInFlightMessages(messages: ChatMessage[]): ChatMessage[] {
  return messages.map((message) => {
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
    }
  })
}

/** 载入截断：整会话 120k 字符、单条 40k 字符，超限截断并补后缀 */
export function sanitizeMessages(messages: ChatMessage[]): ChatMessage[] {
  let totalChars = 0
  return messages.map((message) => {
    const content = message.versions[0]?.content ?? ''
    const needsTruncate = totalChars + content.length > MAX_LOADED_MESSAGES_CHARS
    if (needsTruncate) {
      return {
        ...message,
        versions: [
          {
            id: message.versions[0]?.id ?? message.key,
            content: content.slice(0, 80) + TRUNCATION_SUFFIX,
          },
        ],
      }
    }
    totalChars += content.length
    if (content.length > MAX_LOADED_MESSAGE_CHARS) {
      return {
        ...message,
        versions: [
          {
            id: message.versions[0]?.id ?? message.key,
            content: content.slice(0, MAX_LOADED_MESSAGE_CHARS) + TRUNCATION_SUFFIX,
          },
        ],
      }
    }
    return message
  })
}

/** 单条消息的 UTF-8 字节数（存储配额按字节算） */
function messageByteSize(message: ChatMessage): number {
  return new TextEncoder().encode(JSON.stringify(message)).length
}

/**
 * 按字节预算保留最近的完整消息。
 * 只按条数裁剪不够：长报告一轮就能撑爆 1MB 预算，写失败会把整份消息
 * （含产物卡）一起丢掉，刷新后只剩服务端纯文本历史。
 */
function clampMessagesByBytes(messages: ChatMessage[]): ChatMessage[] {
  const kept: ChatMessage[] = []
  let total = 0
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index]
    const size = messageByteSize(message)
    // 至少保留最新一条，避免超大单条消息导致「一条都不存」
    if (kept.length > 0 && total + size > MAX_STORED_MESSAGES_BYTES) break
    total += size
    kept.unshift(message)
  }
  return kept
}

/**
 * 读某条会话的快照。没有会话记录时回落到旧版全局消息键（仅当它就是当前存档会话，
 * 避免把上一个会话的旧消息挂到刚打开的历史会话上）。
 */
async function loadConversationSnapshot(
  sessionId: string | null
): Promise<StoredConversation | null> {
  const stored = await readStoredConversation(conversationRecordKey(sessionId))
  if (stored) {
    return {
      messages: sanitizeMessages(normalizeInFlightMessages(stored.messages)),
      savedAt: stored.savedAt,
    }
  }
  const legacyOwner =
    readEnvelope<StoredAgentSession>(AI_CHAT_STORAGE_KEYS.agentSession)
      ?.sessionId ?? null
  if (sessionId !== legacyOwner) return null
  const legacy = readEnvelope<ChatMessage[]>(AI_CHAT_STORAGE_KEYS.messages)
  if (!legacy) return null
  return {
    messages: sanitizeMessages(normalizeInFlightMessages(legacy)),
    savedAt: 0,
  }
}

/** 写会话快照（IndexedDB，按会话串行）；返回 savedAt 供跨窗口水位使用 */
async function saveConversationSnapshot(
  sessionId: string | null,
  messages: ChatMessage[]
): Promise<number> {
  // 超限裁剪：最近 MAX_STORED_MESSAGES 条，并按字节预算再裁一次（单轮报告可能很大）
  const clipped = clampMessagesByBytes(messages.slice(-MAX_STORED_MESSAGES))
  const savedAt = Date.now()
  await writeStoredConversation({
    sessionId: conversationRecordKey(sessionId),
    messages: normalizeInFlightMessages(clipped),
    savedAt,
  })
  return savedAt
}

export const aiChatPrefs = {
  loadConfig(): ChatConfig | null {
    return readEnvelope<ChatConfig>(AI_CHAT_STORAGE_KEYS.config)
  },
  saveConfig(config: ChatConfig): void {
    writeEnvelope(AI_CHAT_STORAGE_KEYS.config, config)
  },
  loadConversation(sessionId: string | null): Promise<StoredConversation | null> {
    return loadConversationSnapshot(sessionId)
  },
  saveConversation(
    sessionId: string | null,
    messages: ChatMessage[]
  ): Promise<number> {
    return saveConversationSnapshot(sessionId, messages)
  },
  /** 快照写入时间（无快照返回 0）；写入栅栏用它判断「别的窗口是否写了更新的一份」 */
  async loadConversationSavedAt(sessionId: string | null): Promise<number> {
    const stored = await readStoredConversation(
      conversationRecordKey(sessionId)
    )
    return stored?.savedAt ?? 0
  },
  /** 删除会话快照（清空对话 / 结束会话） */
  deleteConversation(sessionId: string | null): Promise<void> {
    return deleteStoredConversation(conversationRecordKey(sessionId))
  },
  /** 读当前会话消息（兼容旧调用方：不传 sessionId 视为草稿会话） */
  async loadMessages(
    sessionId: string | null = null
  ): Promise<ChatMessage[] | null> {
    return (await loadConversationSnapshot(sessionId))?.messages ?? null
  },
  /** 写当前会话消息（兼容旧调用方：不传 sessionId 视为草稿会话） */
  saveMessages(
    messages: ChatMessage[],
    sessionId: string | null = null
  ): Promise<number> {
    return saveConversationSnapshot(sessionId, messages)
  },
  /** 订阅其他标签页的会话变更（内存态实现为空订阅） */
  subscribeCrossTab(listener: (event: AiChatCrossTabEvent) => void): () => void {
    return subscribeAiChatCrossTabEvents(listener)
  },
  /** 广播会话变更给其他标签页（内存态实现为空操作） */
  publishCrossTab(event: AiChatCrossTabEvent): void {
    publishAiChatCrossTabEvent(event)
  },
  /** 该会话的导出产物索引（服务端历史不含 toolCalls，刷新后靠它补产物卡） */
  loadArtifacts(sessionId: string | null): StudioExportArtifact[] {
    if (!sessionId) return []
    const data = readEnvelope<StoredArtifacts>(AI_CHAT_STORAGE_KEYS.artifacts)
    const items = data?.[sessionId]
    return Array.isArray(items) ? items : []
  },
  saveArtifacts(sessionId: string, artifacts: StudioExportArtifact[]): void {
    if (!sessionId) return
    const data =
      readEnvelope<StoredArtifacts>(AI_CHAT_STORAGE_KEYS.artifacts) ?? {}
    data[sessionId] = artifacts.slice(-MAX_STORED_ARTIFACTS)
    const sessionIds = Object.keys(data)
    if (sessionIds.length > MAX_ARTIFACT_SESSIONS) {
      // 对象键按插入顺序：丢掉最老的会话索引
      delete data[sessionIds[0]]
    }
    writeEnvelope(AI_CHAT_STORAGE_KEYS.artifacts, data)
  },
  loadProviders(): LlmProvider[] | null {
    return readEnvelope<LlmProvider[]>(AI_CHAT_STORAGE_KEYS.providers)
  },
  saveProviders(providers: LlmProvider[]): void {
    writeEnvelope(AI_CHAT_STORAGE_KEYS.providers, providers)
  },
  /** 平台 Agent 会话 id（INT-2507）：刷新后继续同一服务端会话，不丢上下文 */
  loadAgentSession(): StoredAgentSession | null {
    return readEnvelope<StoredAgentSession>(AI_CHAT_STORAGE_KEYS.agentSession)
  },
  /** 传 null 表示结束会话（清空对话 / 服务端会话已失效），移除存档键 */
  saveAgentSession(session: StoredAgentSession | null): void {
    if (!session) {
      try {
        window.localStorage.removeItem(AI_CHAT_STORAGE_KEYS.agentSession)
      } catch {
        // 与写入同策略：存储不可用时静默
      }
      return
    }
    writeEnvelope(AI_CHAT_STORAGE_KEYS.agentSession, session)
  },
}

/**
 * 会话存档读写契约：整页对话走 localStorage（aiChatPrefs），
 * 浮窗侧边会话走内存（createEphemeralAiChatPrefs，关窗即弃）。
 */
export type AiChatPrefs = typeof aiChatPrefs

/** 侧边会话存档：只在内存里，不读写 localStorage（关窗 / 刷新即丢弃） */
export function createEphemeralAiChatPrefs(): AiChatPrefs {
  return {
    loadConfig: () => null,
    saveConfig: () => {},
    // 浮窗侧边会话不落盘：异步接口一律返回空，保持与会话存档同一契约
    loadConversation: () => Promise.resolve(null),
    saveConversation: () => Promise.resolve(0),
    loadConversationSavedAt: () => Promise.resolve(0),
    deleteConversation: () => Promise.resolve(),
    loadMessages: () => Promise.resolve(null),
    saveMessages: () => Promise.resolve(0),
    // 侧边会话只在内存里：不参与跨标签同步
    subscribeCrossTab: () => () => {},
    publishCrossTab: () => {},
    loadArtifacts: () => [],
    saveArtifacts: () => {},
    loadProviders: () => null,
    saveProviders: () => {},
    loadAgentSession: () => null,
    saveAgentSession: () => {},
  }
}
