/**
 * 通知聚合管理器独立单测（application/notifications 层）：
 * - P1：登出/切换账号清空常驻汇总与工具条、旧 groups 不串入新账号、偏好按账号分键隔离；
 * - P2-1：工具条统计与「全部清除」只作用于 notify: 通知层 toast，不误清其他 toast；
 * - P2-2：兜底任务标签「任务 #id」与后续文案之间补空格；
 * - P3-2：toast 摘要使用 rawContent 原文（不带「任务：X · 用例：Y — 」前缀）；
 * - P3-3：已静默任务上限 50 条并支持清空；
 * - P3-5：静默确认 toast 停留 8000ms。
 */
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { toast } from 'sonner'
import { afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest'

import {
  getNotificationToastGroupCount,
  pushNotificationToast,
  resetNotificationToastManager,
  silenceTaskNotification,
  toggleDndNotifications,
} from '@/application/notifications/notification-toast-manager'
import { NotificationToastToolbar } from '@/components/notification-toast-toolbar'
import { Toaster } from '@/components/ui/sonner'
import type { AppNotification } from '@/domain/models/notification'
import { useAuthStore } from '@/infrastructure/stores/auth-store'
import { useNotificationPreferenceStore } from '@/infrastructure/stores/notification-preference-store'
import { NOTIFICATION_MAX_SILENCED_TASKS } from '@/lib/notification-toast-config'

function makeUser(id: string) {
  return {
    id,
    username: `u${id}`,
    displayName: `u${id}`,
    roleName: '',
    permissions: ['*'],
  }
}

function makeTaskError(
  overrides: Partial<AppNotification> = {}
): AppNotification {
  return {
    id: 'log:1',
    tab: 'notice',
    kind: 'error',
    level: 'error',
    toastGroupKey: 'task-log:1:ERROR',
    title: '[ERROR] 任务日志',
    content: '请求失败',
    rawContent: '请求失败',
    createdAt: '2026-12-31T00:00:00Z',
    read: false,
    taskId: '1',
    taskName: '回归任务',
    dedupeKey: 'log:1',
    ...overrides,
  }
}

function renderToasts() {
  return render(
    <>
      <Toaster />
      <NotificationToastToolbar />
    </>
  )
}

function getToastElements(): Element[] {
  return [...document.querySelectorAll('[data-sonner-toast]')]
}

function getToastText(): string {
  return getToastElements()
    .map((el) => el.textContent ?? '')
    .join('\n')
}

describe('notification-toast-manager 账号隔离与清理', () => {
  beforeAll(() => {
    if (!Element.prototype.setPointerCapture) {
      Element.prototype.setPointerCapture = () => undefined
      Element.prototype.releasePointerCapture = () => undefined
      Element.prototype.hasPointerCapture = () => false
    }
  })

  beforeEach(() => {
    localStorage.clear()
    toast.dismiss()
    useAuthStore.setState({ user: makeUser('1') })
    resetNotificationToastManager()
  })

  afterEach(() => {
    toast.dismiss()
    resetNotificationToastManager()
    localStorage.clear()
  })

  it('登出（user 置空）清空常驻汇总与工具条，且不误清非通知 toast', async () => {
    renderToasts()
    act(() => {
      pushNotificationToast(
        makeTaskError({ content: 'A账号错误', rawContent: 'A账号错误' })
      )
      toast.success('保存成功')
    })

    await waitFor(() => {
      expect(screen.getByRole('group', { name: '通知操作' })).toHaveTextContent(
        '共 1 条通知'
      )
    })
    expect(getToastText()).toContain('A账号错误')
    expect(getToastText()).toContain('保存成功')

    act(() => {
      useAuthStore.setState({ user: null })
    })

    await waitFor(() => {
      expect(getToastText()).not.toContain('A账号错误')
    })
    expect(getNotificationToastGroupCount()).toBe(0)
    expect(
      screen.queryByRole('group', { name: '通知操作' })
    ).not.toBeInTheDocument()
    expect(screen.getByText('保存成功')).toBeInTheDocument()
  })

  it('切换账号后同键错误从 1 重新计数，不串入旧账号错误内容', async () => {
    renderToasts()
    act(() => {
      pushNotificationToast(
        makeTaskError({ content: 'A错误1', rawContent: 'A错误1' })
      )
      pushNotificationToast(
        makeTaskError({ content: 'A错误2', rawContent: 'A错误2' })
      )
    })
    await waitFor(() => {
      expect(getToastText()).toContain('共 2 条')
    })

    act(() => {
      useAuthStore.setState({ user: makeUser('2') })
    })
    await waitFor(() => {
      expect(getToastElements()).toHaveLength(0)
    })
    expect(getNotificationToastGroupCount()).toBe(0)

    act(() => {
      pushNotificationToast(
        makeTaskError({ content: 'B错误1', rawContent: 'B错误1' })
      )
    })
    await waitFor(() => {
      expect(getToastText()).toContain('共 1 条')
    })
    expect(getToastText()).toContain('B错误1')
    expect(getToastText()).not.toContain('A错误')
  })

  it('免打扰/静默偏好按账号分键：A 不串入 B，切回 A 恢复', async () => {
    renderToasts()
    act(() => {
      toggleDndNotifications()
      silenceTaskNotification('7', '任务 #7')
    })
    expect(useNotificationPreferenceStore.getState().dndEnabled).toBe(true)
    expect(
      useNotificationPreferenceStore
        .getState()
        .silencedTasks.map((item) => item.taskId)
    ).toEqual(['7'])
    expect(localStorage.getItem('iatp:notify:v1:prefs:1')).toContain(
      '"dndEnabled":true'
    )

    act(() => {
      useAuthStore.setState({ user: makeUser('2') })
    })
    await waitFor(() => {
      expect(useNotificationPreferenceStore.getState().dndEnabled).toBe(false)
    })
    expect(useNotificationPreferenceStore.getState().silencedTasks).toEqual([])

    // B 不受 A 免打扰影响，通知正常弹出
    act(() => {
      pushNotificationToast(
        makeTaskError({ content: 'B错误', rawContent: 'B错误' })
      )
    })
    await waitFor(() => {
      expect(getToastElements()).toHaveLength(1)
    })

    act(() => {
      useNotificationPreferenceStore.getState().setDndEnabled(true)
    })
    expect(localStorage.getItem('iatp:notify:v1:prefs:2')).toContain(
      '"dndEnabled":true'
    )
    expect(localStorage.getItem('iatp:notify:v1:prefs:1')).toContain(
      '"dndEnabled":true'
    )

    // 切回 A 恢复 A 自己的偏好
    act(() => {
      useAuthStore.setState({ user: makeUser('1') })
    })
    await waitFor(() => {
      expect(useNotificationPreferenceStore.getState().dndEnabled).toBe(true)
    })
    expect(
      useNotificationPreferenceStore
        .getState()
        .silencedTasks.map((item) => item.taskId)
    ).toEqual(['7'])
  })

  it('「全部清除」只清通知层 toast，不误清登录失败/保存成功等非通知 toast', async () => {
    const user = userEvent.setup()
    renderToasts()
    act(() => {
      pushNotificationToast(
        makeTaskError({ content: '通知错误', rawContent: '通知错误' })
      )
      toast.success('保存成功')
      toast.error('登录失败：账号或密码错误')
    })

    await waitFor(() => {
      expect(screen.getByRole('group', { name: '通知操作' })).toHaveTextContent(
        '共 1 条通知'
      )
    })
    await user.click(screen.getByRole('button', { name: '全部清除' }))

    await waitFor(() => {
      expect(
        screen.queryByRole('group', { name: '通知操作' })
      ).not.toBeInTheDocument()
    })
    await waitFor(() => {
      expect(getToastText()).not.toContain('通知错误')
    })
    expect(screen.getByText('保存成功')).toBeInTheDocument()
    expect(screen.getByText('登录失败：账号或密码错误')).toBeInTheDocument()
    expect(getNotificationToastGroupCount()).toBe(0)
  })

  it('兜底任务标签与静默文案补空格，toast 摘要使用 rawContent 去前缀，确认 toast 停留 8000ms', async () => {
    renderToasts()
    act(() => {
      pushNotificationToast(
        makeTaskError({
          id: 'log:5',
          dedupeKey: 'log:5',
          toastGroupKey: 'task-log:5:ERROR',
          taskId: '5',
          taskName: '任务 #5',
          content: '任务：任务 #5 · 用例：case-1 — 原始错误内容',
          rawContent: '原始错误内容',
        })
      )
    })
    await waitFor(() => {
      expect(getToastText()).toContain('任务 #5 执行报错（共 1 条）')
    })
    expect(getToastText()).toContain('原始错误内容')
    expect(getToastText()).not.toContain('任务：任务 #5')

    act(() => {
      silenceTaskNotification('5', '任务 #5')
    })
    await waitFor(() => {
      expect(getToastText()).toContain('已静默任务 #5 的通知')
    })
    const silenceToast = toast
      .getToasts()
      .find((item) => item.id === 'notify:silence:5') as
      | { duration?: number }
      | undefined
    expect(silenceToast?.duration).toBe(8000)
  })

  it('已静默任务列表上限 50 条并支持清空', () => {
    for (let i = 1; i <= 55; i += 1) {
      useNotificationPreferenceStore
        .getState()
        .silenceTask(String(i), `任务 #${i}`)
    }
    const tasks = useNotificationPreferenceStore.getState().silencedTasks
    expect(tasks).toHaveLength(NOTIFICATION_MAX_SILENCED_TASKS)
    expect(tasks[0].taskId).toBe('6')
    expect(tasks[tasks.length - 1].taskId).toBe('55')

    useNotificationPreferenceStore.getState().clearSilencedTasks()
    expect(useNotificationPreferenceStore.getState().silencedTasks).toEqual([])
  })
})
