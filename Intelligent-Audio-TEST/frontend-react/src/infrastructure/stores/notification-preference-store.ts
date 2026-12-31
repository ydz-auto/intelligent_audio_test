/**
 * 站内通知免打扰偏好 store（infrastructure/stores 层）。
 *
 * 持久化范围：localStorage（`iatp:notify:v1:prefs`）——按浏览器/账号本地保存，
 * 刷新页面与重新登录后仍生效，不跨设备同步。
 * - dndEnabled：全局免打扰（通知仍进入通知中心列表，但不再自动弹 toast）
 * - silencedTasks：按任务静默（该任务的错误/警告不再弹 toast，仍保留在通知中心）
 *
 * 恢复入口：通知中心 Popover 的免打扰开关与「已静默任务」列表（取消静默），
 * 以及静默任务时的确认 toast（「取消静默」动作）。
 */
import { create } from 'zustand'
import { createJSONStorage, persist } from 'zustand/middleware'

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
  toggleTaskSilence: (taskId: string, label?: string) => void
  isTaskSilenced: (taskId?: string) => boolean
  /** 全局免打扰或指定任务静默（无 taskId 时仅受全局免打扰影响） */
  isMuted: (taskId?: string) => boolean
}

export const useNotificationPreferenceStore = create<NotificationPreferenceState>()(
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
          const exists = state.silencedTasks.some((item) => item.taskId === taskId)
          if (exists) {
            return {
              silencedTasks: state.silencedTasks.map((item) =>
                item.taskId === taskId ? { taskId, label: display } : item
              ),
            }
          }
          return {
            silencedTasks: [...state.silencedTasks, { taskId, label: display }],
          }
        })
      },
      unsilenceTask: (taskId) =>
        set((state) => ({
          silencedTasks: state.silencedTasks.filter((item) => item.taskId !== taskId),
        })),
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
        return Boolean(taskId) && state.silencedTasks.some((item) => item.taskId === taskId)
      },
    }),
    {
      name: 'iatp:notify:v1:prefs',
      storage: createJSONStorage(() => localStorage),
      partialize: (state) => ({
        dndEnabled: state.dndEnabled,
        silencedTasks: state.silencedTasks,
      }),
    }
  )
)
