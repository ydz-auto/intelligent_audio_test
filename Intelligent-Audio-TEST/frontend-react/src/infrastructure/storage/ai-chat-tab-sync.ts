/**
 * AI 对话跨标签页同步（infrastructure 层；照 newAPI ai-chat 的会话记录口径收口）。
 *
 * 背景：/ai-chat 的会话 id、消息快照原先只有一份全局 localStorage 键，两个窗口各持一份内存
 * 副本、最后写赢，表现为「开两个窗口互相干扰 / 在跑的回复被另一窗口判成失败」。
 * 这里做两件事：
 * 1. 广播：会话快照落盘、切换会话时通知其他标签页（写独立事件键，`storage` 事件天然
 *    只在其他标签页触发）；
 * 2. 归属：记录「本标签页是否有在办 run」，持久化层据此做写入栅栏——在跑的标签页说了算，
 *    被动标签页不拿旧快照覆盖新快照。
 */
import { AI_CHAT_STORAGE_KEYS } from '@/domain/models/aiChat'

/** 跨标签页事件：会话快照已更新 / 当前会话已切换 */
export type AiChatCrossTabEvent =
  | { type: 'conversation'; sessionId: string | null; savedAt: number }
  | { type: 'session'; sessionId: string | null; runId: string | null }

type StoredTabEvent = AiChatCrossTabEvent & { nonce: number }

/**
 * 本标签页在办 run 数：同一标签页可能同时有主对话与浮窗侧边会话两套 run store，
 * 只有都没有在办 run 时才允许「被动标签页不夺写」的栅栏生效。
 */
let activeRunCount = 0

export function setLocalChatRunActive(active: boolean): void {
  activeRunCount = active
    ? activeRunCount + 1
    : Math.max(0, activeRunCount - 1)
}

export function isLocalChatRunActive(): boolean {
  return activeRunCount > 0
}

/**
 * 广播事件。写独立事件键（值带 nonce，保证连续两次相同事件也会触发 storage），
 * 存储不可用（隐私模式 / 配额满）时静默降级为「不同步」。
 */
export function publishAiChatCrossTabEvent(event: AiChatCrossTabEvent): void {
  if (typeof window === 'undefined') return
  try {
    const payload: StoredTabEvent = { ...event, nonce: Date.now() + Math.random() }
    window.localStorage.setItem(
      AI_CHAT_STORAGE_KEYS.tabEvent,
      JSON.stringify(payload)
    )
  } catch {
    // 跨标签同步是增强项：写失败不影响本页会话
  }
}

/** 订阅其他标签页的广播；返回取消订阅函数（当前标签页自己的写入不会回调） */
export function subscribeAiChatCrossTabEvents(
  listener: (event: AiChatCrossTabEvent) => void
): () => void {
  if (typeof window === 'undefined') return () => {}
  const handler = (event: StorageEvent) => {
    if (event.key !== AI_CHAT_STORAGE_KEYS.tabEvent || !event.newValue) return
    try {
      const parsed = JSON.parse(event.newValue) as StoredTabEvent
      if (!parsed || typeof parsed.type !== 'string') return
      listener(parsed)
    } catch {
      // 同源其他页面写入的畸形事件：忽略
    }
  }
  window.addEventListener('storage', handler)
  return () => window.removeEventListener('storage', handler)
}
