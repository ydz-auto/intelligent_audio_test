/**
 * 登出确认弹窗清理通知层回归（P1）：
 * 常驻任务错误汇总/工具条在确认登出后立即清空，并返回登录页。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  getNotificationToastGroupCount,
  pushNotificationToast,
  resetNotificationToastManager,
} from '@/application/notifications/notification-toast-manager'
import { NotificationToastToolbar } from '@/components/notification-toast-toolbar'
import { SignOutDialog } from '@/components/sign-out-dialog'
import { Toaster } from '@/components/ui/sonner'
import type { AppNotification } from '@/domain/models/notification'
import { useAuthStore } from '@/infrastructure/stores/auth-store'

const navigateMock = vi.hoisted(() => vi.fn())
const queryClearMock = vi.hoisted(() => vi.fn())
const logoutMock = vi.hoisted(() => vi.fn().mockResolvedValue(undefined))

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigateMock,
}))

vi.mock('@tanstack/react-query', () => ({
  useQueryClient: () => ({ clear: queryClearMock }),
}))

vi.mock('@/infrastructure/api/authApi', () => ({
  authApi: {
    logout: logoutMock,
  },
}))

const taskError: AppNotification = {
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
}

describe('SignOutDialog 登出清理通知层', () => {
  beforeEach(() => {
    localStorage.clear()
    toast.dismiss()
    navigateMock.mockReset()
    queryClearMock.mockReset()
    logoutMock.mockClear()
    useAuthStore.setState({
      user: {
        id: '1',
        username: 'u1',
        displayName: 'u1',
        roleName: '',
        permissions: ['*'],
      },
    })
    resetNotificationToastManager()
  })

  afterEach(() => {
    toast.dismiss()
    resetNotificationToastManager()
    localStorage.clear()
  })

  it('确认登出后常驻错误汇总与工具条清空并跳转登录页', async () => {
    const user = userEvent.setup()
    render(
      <>
        <Toaster />
        <NotificationToastToolbar />
        <SignOutDialog open onOpenChange={() => undefined} />
      </>
    )

    pushNotificationToast(taskError)
    await waitFor(() => {
      expect(screen.getByRole('group', { name: '通知操作' })).toHaveTextContent(
        '共 1 条通知'
      )
    })

    await user.click(screen.getByRole('button', { name: '登出' }))

    await waitFor(() => {
      expect(navigateMock).toHaveBeenCalledWith({ to: '/login' })
    })
    expect(logoutMock).toHaveBeenCalledTimes(1)
    expect(queryClearMock).toHaveBeenCalledTimes(1)
    await waitFor(() => {
      expect(
        screen.queryByRole('group', { name: '通知操作' })
      ).not.toBeInTheDocument()
    })
    await waitFor(() => {
      expect(document.body.textContent).not.toContain('请求失败')
    })
    expect(getNotificationToastGroupCount()).toBe(0)
    expect(useAuthStore.getState().user).toBeNull()
  })
})
