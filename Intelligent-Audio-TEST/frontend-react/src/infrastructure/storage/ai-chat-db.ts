/**
 * AI 对话会话快照持久化（infrastructure 层；照 newAPI ai-chat chat-db.ts 口径）。
 *
 * 一条会话一条记录存 IndexedDB（`conversations`，keyPath=sessionId），消息随会话一起存；
 * localStorage 只留 UI 偏好 / 当前会话 id / 产物索引，不再有「一份全局消息大 JSON」。
 *
 * 两个实现细节照参考实现：
 * 1. 写入按会话串行排队（`pendingWrites` + 在办写循环），排队中只保留最新一份，
 *    同一会话的写不会乱序；
 * 2. IndexedDB 不可用（隐私模式 / jsdom 测试环境）时回落 localStorage 的会话键，
 *    读写语义与返回值保持一致（能力降级，不影响功能）。
 */
import type { ChatMessage } from '@/domain/models/aiChat'
import { AI_CHAT_STORAGE_KEYS } from '@/domain/models/aiChat'

/** 单条会话快照（存储形态；上层按 sessionId 再包一层） */
export type StoredConversation = {
  messages: ChatMessage[]
  /** 写入时间（毫秒）；旧版迁移上来的存档为 0（任何新写入都应胜过它） */
  savedAt: number
}

type ConversationRecord = StoredConversation & { sessionId: string }

const DB_NAME = 'iatp-ai-chat-db'
const DB_VERSION = 1
const STORE_CONVERSATIONS = 'conversations'
const FALLBACK_STORAGE_VERSION = 1

let dbPromise: Promise<IDBDatabase | null> | null = null

function openChatDb(): Promise<IDBDatabase | null> {
  if (dbPromise) return dbPromise
  if (typeof indexedDB === 'undefined' || indexedDB === null) {
    dbPromise = Promise.resolve(null)
    return dbPromise
  }
  dbPromise = new Promise<IDBDatabase | null>((resolve) => {
    try {
      const request = indexedDB.open(DB_NAME, DB_VERSION)
      request.addEventListener('upgradeneeded', () => {
        const db = request.result
        if (!db.objectStoreNames.contains(STORE_CONVERSATIONS)) {
          db.createObjectStore(STORE_CONVERSATIONS, { keyPath: 'sessionId' })
        }
      })
      request.addEventListener('success', () => {
        const db = request.result
        // 其他标签页升级版本时主动放行，避免旧连接把新版本卡在 blocked
        db.addEventListener('versionchange', () => db.close())
        resolve(db)
      })
      request.addEventListener('error', () => resolve(null))
      request.addEventListener('blocked', () => resolve(null))
    } catch {
      resolve(null)
    }
  })
  return dbPromise
}

// ===== localStorage 回落（IndexedDB 不可用 / 测试环境） =====

function fallbackKey(sessionId: string): string {
  return `${AI_CHAT_STORAGE_KEYS.conversationPrefix}${sessionId}`
}

function readFallback(sessionId: string): StoredConversation | null {
  try {
    const raw = window.localStorage.getItem(fallbackKey(sessionId))
    if (!raw) return null
    const parsed = JSON.parse(raw) as {
      version: number
      data: StoredConversation
    }
    if (parsed.version !== FALLBACK_STORAGE_VERSION) return null
    return parsed.data ?? null
  } catch {
    return null
  }
}

function writeFallback(record: ConversationRecord): void {
  try {
    window.localStorage.setItem(
      fallbackKey(record.sessionId),
      JSON.stringify({
        version: FALLBACK_STORAGE_VERSION,
        data: { messages: record.messages, savedAt: record.savedAt },
      })
    )
  } catch {
    // 容量超限 / 存储不可用：静默（与旧策略一致）
  }
}

function deleteFallback(sessionId: string): void {
  try {
    window.localStorage.removeItem(fallbackKey(sessionId))
  } catch {
    // 存储不可用：静默
  }
}

// ===== IndexedDB 读写 =====

async function readRecord(sessionId: string): Promise<StoredConversation | null> {
  const db = await openChatDb()
  if (!db) return readFallback(sessionId)
  try {
    const record = await new Promise<ConversationRecord | null>(
      (resolve, reject) => {
        const tx = db.transaction(STORE_CONVERSATIONS, 'readonly')
        const request = tx.objectStore(STORE_CONVERSATIONS).get(sessionId)
        request.addEventListener('success', () =>
          resolve((request.result as ConversationRecord | undefined) ?? null)
        )
        request.addEventListener('error', () => reject(request.error))
        tx.addEventListener('error', () => reject(tx.error))
      }
    )
    if (record) return { messages: record.messages, savedAt: record.savedAt }
    // IndexedDB 可用但记录为空：兼容旧版遗留的 localStorage 会话键
    return readFallback(sessionId)
  } catch {
    return readFallback(sessionId)
  }
}

async function writeRecord(record: ConversationRecord): Promise<void> {
  const db = await openChatDb()
  if (!db) {
    writeFallback(record)
    return
  }
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_CONVERSATIONS, 'readwrite')
      tx.objectStore(STORE_CONVERSATIONS).put(record)
      tx.addEventListener('complete', () => resolve())
      tx.addEventListener('error', () => reject(tx.error))
      tx.addEventListener('abort', () => reject(tx.error))
    })
  } catch {
    // 写失败（配额 / 连接被关）回落 localStorage，保证最新快照仍可读
    writeFallback(record)
  }
}

/** 读会话快照（IndexedDB 优先，旧版 localStorage 键兜底） */
export async function readStoredConversation(
  sessionId: string
): Promise<StoredConversation | null> {
  return readRecord(sessionId)
}

// ===== 按会话串行写（排队中只保留最新一份） =====

const pendingWrites = new Map<string, ConversationRecord>()
const inFlightWrites = new Map<string, Promise<void>>()

function flushWrites(sessionId: string): Promise<void> {
  const loop = (async () => {
    try {
      for (;;) {
        const next = pendingWrites.get(sessionId)
        if (!next) break
        pendingWrites.delete(sessionId)
        await writeRecord(next)
      }
    } finally {
      inFlightWrites.delete(sessionId)
    }
    // 收尾窗口里又排进来的写：补一轮，避免最新一份被晾在队列里
    if (pendingWrites.has(sessionId) && !inFlightWrites.has(sessionId)) {
      const next = flushWrites(sessionId)
      inFlightWrites.set(sessionId, next)
      await next
    }
  })()
  inFlightWrites.set(sessionId, loop)
  return loop
}

/** 写会话快照；同一会话串行，返回时该会话队列已排空 */
export function writeStoredConversation(
  record: ConversationRecord
): Promise<void> {
  pendingWrites.set(record.sessionId, record)
  const existing = inFlightWrites.get(record.sessionId)
  if (existing) return existing
  return flushWrites(record.sessionId)
}

/** 删除会话快照（清空对话 / 结束会话） */
export async function deleteStoredConversation(
  sessionId: string
): Promise<void> {
  pendingWrites.delete(sessionId)
  deleteFallback(sessionId)
  const db = await openChatDb()
  if (!db) return
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_CONVERSATIONS, 'readwrite')
      tx.objectStore(STORE_CONVERSATIONS).delete(sessionId)
      tx.addEventListener('complete', () => resolve())
      tx.addEventListener('error', () => reject(tx.error))
      tx.addEventListener('abort', () => reject(tx.error))
    })
  } catch {
    // 删除失败留待下次写入覆盖：不影响当前会话
  }
}
