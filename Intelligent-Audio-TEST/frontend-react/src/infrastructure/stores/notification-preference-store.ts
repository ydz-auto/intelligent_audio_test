/**
 * 站内通知免打扰偏好 store（infrastructure/stores 层）。
 *
 * 持久化范围：localStorage，按账号分键 `iatp:notify:v1:prefs:<userId>`
 * （未登录时为 `:anonymous` 且登出复位后立即移除，不保留匿名偏好）。
 * - dndEnabled：全局免打扰（通知仍进入通知中心列表，但不再自动弹 toast）
 * - silencedTasks：按任务静默（该任务的错误/警告不再弹 toast，仍保留在通知中心）
 *
 * 账号隔离：登出/切换账号时由 notification-toast-manager 订阅 auth-store 调用
 * `switchAccount(userId)` 载入目标账号偏好（登出复位为空），旧账号偏好留在其
 * 自己的键下，切回旧账号可恢复，不会串入下一个账号。
 *
 * 恢复入口：通知中心 Popover 的免打扰开关与「已静默任务」列表（取消静默/全部恢复），
 * 以及静默任务时的确认 toast（「取消静默」动作）。
 */
import { create } from 'zustand'
import {
  createJSONStorage,
  persist,
  type StateStorage,
} from 'zustand/middleware'

import { useAuthStore } from '@/infrastructure/stores/auth-store'
import { NOTIFICATION_MAX_SILENCED_TASKS } from '@/lib/notification-toast-config'

export type SilencedTask = {
  taskId: string
  /** 展示名（任务名或「任务 #id」兜底） */
  label: string
}

type NotificationPreferenceState = {
  dndEnabled: boolean
  silencedTasks: SilencedTask[]
  setDndEnabled: (enabled: boolean) => void
  toggleDnd: () => void
  silenceTask: (taskId: string, label?: string) => void
  unsilenceTask: (taskId: string) => void
  clearSilencedTasks: () => void
  toggleTaskSilence: (taskId: string, label?: string) => void
  isTaskSilenced: (taskId?: string) => boolean
  /** 全局免打扰或指定任务静默（无 taskId 时仅受全局免打扰影响） */
  isMuted: (taskId?: string) => boolean
  /** 账号切换/登出：载入目标账号偏好；userId 为 null 时复位为空并移除匿名键 */
  switchAccount: (userId: string | null) => void
}

const PREFS_STORAGE_BASE = 'iatp:notify:v1:prefs'

/** 偏好存储键：按账号分键（`iatp:notify:v1:prefs:<userId>`；未登录 `:anonymous`） */
export function notificationPrefStorageKey(
  userId: string | null | undefined
): string {
  const normalized = userId == null ? '' : String(userId).trim()
  return `${PREFS_STORAGE_BASE}:${normalized || 'anonymous'}`
}

function currentAuthUserId(): string | null {
  const id = useAuthStore.getState().user?.id
  if (id == null) return null
  const normalized = String(id).trim()
  return normalized || null
}

function normalizeSilencedTasks(value: unknown): SilencedTask[] {
  if (!Array.isArray(value)) return []
  const tasks: SilencedTask[] = []
  for (const raw of value) {
    if (!raw || typeof raw !== 'object') continue
    const record = raw as { taskId?: unknown; label?: unknown }
    const taskId = typeof record.taskId === 'string' ? record.taskId.trim() : ''
    if (!taskId) continue
    const label =
      typeof record.label === 'string' && record.label.trim()
        ? record.label.trim()
        : `任务 #${taskId}`
    tasks.push({ taskId, label })
  }
  return tasks.slice(-NOTIFICATION_MAX_SILENCED_TASKS)
}

function readStoredPreferences(userId: string | null): {
  dndEnabled: boolean
  silencedTasks: SilencedTask[]
} {
  if (!userId) return { dndEnabled: false, silencedTasks: [] }
  try {
    const raw = localStorage.getItem(notificationPrefStorageKey(userId))
    if (!raw) return { dndEnabled: false, silencedTasks: [] }
    const parsed = JSON.parse(raw) as {
      state?: { dndEnabled?: unknown; silencedTasks?: unknown }
    }
    return {
      dndEnabled: parsed?.state?.dndEnabled === true,
      silencedTasks: normalizeSilencedTasks(parsed?.state?.silencedTasks),
    }
  } catch {
    return { dndEnabled: false, silencedTasks: [] }
  }
}

/** 按当前登录账号动态路由持久化键（zustand persist 不感知账号变化，由 switchAccount 重载） */
const accountScopedStorage: StateStorage = {
  getItem: (name) => {
    try {
      return localStorage.getItem(
        `${name}:${currentAuthUserId() ?? 'anonymous'}`
      )
    } catch {
      return null
    }
  },
  setItem: (name, value) => {
    try {
      localStorage.setItem(
        `${name}:${currentAuthUserId() ?? 'anonymous'}`,
        value
      )
    } catch {
      // 存储不可用时仅保留内存态
    }
  },
  removeItem: (name) => {
    try {
      localStorage.removeItem(
        `${name}:${currentAuthUserId() ?? 'anonymous'}`
      )
    } catch {
      // 存储不可用时忽略
    }
  },
}

export const useNotificationPreferenceStore =
  create<NotificationPreferenceState>()(
    persist(
      (set, get) => ({
        dndEnabled: false,
        silencedTasks: [],
        setDndEnabled: (enabled) => set({ dndEnabled: enabled }),
        toggleDnd: () => set((state) => ({ dndEnabled: !state.dndEnabled })),
        silenceTask: (taskId, label) => {
          if (!taskId) return
          const display = label?.trim() || `任务 #${taskId}`
          set((state) => {
            const exists = state.silencedTasks.some(
              (item) => item.taskId === taskId
            )
            if (exists) {
              return {
                silencedTasks: state.silencedTasks.map((item) =>
                  item.taskId === taskId ? { taskId, label: display } : item
                ),
              }
            }
            return {
              silencedTasks: [
                ...state.silencedTasks,
                { taskId, label: display },
              ].slice(-NOTIFICATION_MAX_SILENCED_TASKS),
            }
          })
        },
        unsilenceTask: (taskId) =>
          set((state) => ({
            silencedTasks: state.silencedTasks.filter(
              (item) => item.taskId !== taskId
            ),
          })),
        clearSilencedTasks: () => set({ silencedTasks: [] }),
        toggleTaskSilence: (taskId, label) => {
          if (get().isTaskSilenced(taskId)) get().unsilenceTask(taskId)
          else get().silenceTask(taskId, label)
        },
        isTaskSilenced: (taskId) =>
          Boolean(taskId) &&
          get().silencedTasks.some((item) => item.taskId === taskId),
        isMuted: (taskId) => {
          const state = get()
          if (state.dndEnabled) return true
          return (
            Boolean(taskId) &&
            state.silencedTasks.some((item) => item.taskId === taskId)
          )
        },
        switchAccount: (userId) => {
          const normalized =
            userId == null ? null : String(userId).trim() || null
          const next = readStoredPreferences(normalized)
          set(next)
          if (!normalized) {
            try {
              localStorage.removeItem(notificationPrefStorageKey(null))
            } catch {
              // 存储不可用时忽略
            }
          }
        },
      }),
      {
        name: PREFS_STORAGE_BASE,
        storage: createJSONStorage(() => accountScopedStorage),
        partialize: (state) => ({
          dndEnabled: state.dndEnabled,
          silencedTasks: state.silencedTasks,
        }),
      }
    )
  )
