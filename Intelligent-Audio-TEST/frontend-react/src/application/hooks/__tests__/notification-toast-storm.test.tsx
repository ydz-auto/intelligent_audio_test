/**
 * 站内通知（右下角 toast）聚合/去重/静默/长文本回归测试。
 *
 * 覆盖 owner 反馈：
 * - 任务执行大量报错时按「任务 + 级别」合并为一条带计数的汇总 toast，计数增长原地更新不新增；
 * - 超过同时显示上限（3 条）折叠并由工具条汇总，可一键「全部清除」；
 * - 按任务静默后同任务错误不再弹出（仍进通知中心列表），取消静默后恢复；
 * - 全局免打扰持久化到 localStorage，开启期间不弹通知；
 * - 长文本默认截断摘要、可展开/收起且展开区限高滚动，关闭按钮始终可关闭。
 */
import { readFileSync } from 'node:fs'

import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { toast } from 'sonner'
import type { Mock } from 'vitest'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import { useNotifications } from '@/application/hooks/use-notifications'
import {
  getNotificationToastGroupCount,
  resetNotificationToastManager,
} from '@/application/notifications/notification-toast-manager'
import { NotificationToastToolbar } from '@/components/notification-toast-toolbar'
import { Toaster } from '@/components/ui/sonner'
import { useSystemOptions } from '@/application/settings/use-system-options'
import {
  isTaskOwnedByUser,
  resolveNotificationNames,
  subscribeNotificationStream,
} from '@/infrastructure/api/notificationApi'
import { useNotificationReadStore } from '@/infrastructure/stores/notification-read-store'
import { useNotificationPreferenceStore } from '@/infrastructure/stores/notification-preference-store'
import { useAuthStore } from '@/infrastructure/stores/auth-store'
import type { AppNotification } from '@/domain/models/notification'

vi.mock('@/application/settings/use-system-options', () => ({
  useSystemOptions: vi.fn(),
}))

vi.mock('@/infrastructure/api/notificationApi', () => ({
  subscribeNotificationStream: vi.fn(),
  resolveNotificationNames: vi.fn(),
  isTaskOwnedByUser: vi.fn(),
}))

const mockSubscribe = subscribeNotificationStream as Mock
const mockResolveNames = resolveNotificationNames as Mock
const mockIsTaskOwned = isTaskOwnedByUser as Mock
const mockUseSystemOptions = useSystemOptions as Mock

function makeUser(permissions: string[]) {
  return {
    id: '1',
    username: 'u',
    displayName: 'u',
    roleName: '',
    permissions,
  }
}

function makeTaskError(
  index: number,
  overrides: Partial<AppNotification> = {}
): AppNotification {
  return {
    id: `log:${index}`,
    tab: 'notice',
    kind: 'error',
    level: 'error',
    toastGroupKey: 'task-log:1:ERROR',
    title: '[ERROR] 任务日志',
    content: `请求失败 #${index}`,
    createdAt: '2026-12-31T00:00:00Z',
    read: false,
    taskId: '1',
    taskName: '回归任务',
    dedupeKey: `log:${index}`,
    ...overrides,
  }
}

function makeReportSuccess(index: number): AppNotification {
  return {
    id: `report:${index}`,
    tab: 'notice',
    kind: 'report',
    level: 'success',
    title: `报告 #${index}`,
    content: '报告已生成',
    createdAt: '2026-12-31T00:00:00Z',
    read: false,
    reportId: String(index),
    dedupeKey: `report:${index}`,
  }
}

function NotificationHarness() {
  const notifications = useNotifications()
  return (
    <>
      <Toaster />
      <NotificationToastToolbar />
      <output data-testid='notice-count'>{notifications.notice.length}</output>
      <output data-testid='dnd-state'>{String(notifications.dndEnabled)}</output>
      <output data-testid='silenced-state'>
        {(notifications.silencedTasks ?? [])
          .map((task) => task.taskId)
          .join(',')}
      </output>
      <button onClick={() => notifications.toggleDnd?.()}>切换免打扰</button>
      <button onClick={() => notifications.clearAllToasts?.()}>调用清除</button>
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

function getHandlers() {
  return mockSubscribe.mock.calls[0][0] as {
    onEvent: (item: AppNotification) => void
  }
}

describe('站内通知 toast 聚合与去重', () => {
  beforeAll(() => {
    // jsdom 未实现 Pointer Capture（Sonner 卡片 pointerdown 会调用）
    if (!Element.prototype.setPointerCapture) {
      Element.prototype.setPointerCapture = () => undefined
      Element.prototype.releasePointerCapture = () => undefined
      Element.prototype.hasPointerCapture = () => false
    }
  })

  beforeEach(() => {
    toast.dismiss()
    resetNotificationToastManager()
    localStorage.clear()
    useAuthStore.setState({
      user: makeUser(['sse:read', 'option:read', 'task:read', 'report:read']),
    })
    useNotificationReadStore.setState({
      lastReadEventSeq: 0,
      readAnnouncementIds: [],
    })
    mockUseSystemOptions.mockReturnValue({
      data: { 'site.notice': '' },
      isLoading: false,
    })
    mockSubscribe.mockReset()
    mockSubscribe.mockReturnValue(() => {})
    mockResolveNames.mockReset()
    mockResolveNames.mockImplementation(async (item: AppNotification) => item)
    mockIsTaskOwned.mockReset()
    mockIsTaskOwned.mockResolvedValue(true)
  })

  afterEach(() => {
    toast.dismiss()
    resetNotificationToastManager()
    vi.useRealTimers()
  })

  it('同一任务大量报错只保留一条汇总 toast，计数增长原地更新不新增', async () => {
    render(<NotificationHarness />)
    const handlers = getHandlers()

    for (let i = 1; i <= 8; i += 1) {
      act(() => {
        handlers.onEvent(makeTaskError(i))
      })
      await waitFor(() => {
        expect(getToastText()).toContain(`共 ${i} 条`)
      })
      expect(getToastElements()).toHaveLength(1)
    }

    const toastEl = getToastElements()[0]
    expect(toastEl).toHaveTextContent('任务「回归任务」执行报错（共 8 条）')
    expect(toastEl).toHaveTextContent('请求失败 #8')
    expect(getToastText()).not.toContain('请求失败 #1')
  })

  it('同一任务不同级别与不同任务分别聚合为独立汇总 toast', async () => {
    render(<NotificationHarness />)
    const handlers = getHandlers()

    act(() => {
      handlers.onEvent(makeTaskError(1))
      handlers.onEvent(makeTaskError(2))
      handlers.onEvent(
        makeTaskError(3, {
          id: 'log:w1',
          dedupeKey: 'log:w1',
          toastGroupKey: 'task-log:1:WARNING',
          level: 'warning',
          title: '[WARNING] 任务日志',
          content: '响应偏慢',
        })
      )
      handlers.onEvent(
        makeTaskError(4, {
          id: 'log:t2',
          dedupeKey: 'log:t2',
          toastGroupKey: 'task-log:2:ERROR',
          taskId: '2',
          taskName: '任务B',
          content: '任务B失败',
        })
      )
    })

    await waitFor(() => {
      expect(getToastElements()).toHaveLength(3)
    })
    const text = getToastText()
    expect(text).toContain('任务「回归任务」执行报错（共 2 条）')
    expect(text).toContain('任务「回归任务」执行警告（共 1 条）')
    expect(text).toContain('任务「任务B」执行报错（共 1 条）')
  })

  it('超过同时显示上限（3 条）折叠为前 3 条，工具条汇总数量并支持全部清除', async () => {
    const user = userEvent.setup()
    render(<NotificationHarness />)
    const handlers = getHandlers()

    for (let taskIndex = 1; taskIndex <= 5; taskIndex += 1) {
      act(() => {
        handlers.onEvent(
          makeTaskError(taskIndex, {
            id: `log:task-${taskIndex}`,
            dedupeKey: `log:task-${taskIndex}`,
            toastGroupKey: `task-log:${taskIndex}:ERROR`,
            taskId: String(taskIndex),
            taskName: `任务${taskIndex}`,
          })
        )
      })
    }

    await waitFor(() => {
      expect(getToastElements()).toHaveLength(5)
    })
    expect(
      document.querySelectorAll('[data-sonner-toast][data-visible="true"]')
    ).toHaveLength(3)
    const toolbar = screen.getByRole('group', { name: '通知操作' })
    expect(toolbar).toHaveTextContent('共 5 条通知（已折叠 2 条）')

    await user.click(screen.getByRole('button', { name: '全部清除' }))
    await waitFor(() => {
      expect(getToastElements()).toHaveLength(0)
    })
    expect(screen.queryByRole('group', { name: '通知操作' })).not.toBeInTheDocument()
    expect(getNotificationToastGroupCount()).toBe(0)

    // 清除后同组错误重新计数（不会沿用被清除前的计数）
    act(() => {
      handlers.onEvent(makeTaskError(1))
    })
    await waitFor(() => {
      expect(getToastText()).toContain('共 1 条')
    })
  })

  it('按任务静默后同任务错误不再弹出（仍进通知中心列表），取消静默后恢复', async () => {
    const user = userEvent.setup()
    render(<NotificationHarness />)
    const handlers = getHandlers()

    act(() => {
      handlers.onEvent(makeTaskError(1))
    })
    await waitFor(() => {
      expect(getToastText()).toContain('任务「回归任务」执行报错（共 1 条）')
    })

    await user.click(screen.getByRole('button', { name: '静默该任务' }))
    await waitFor(() => {
      expect(screen.getByTestId('silenced-state')).toHaveTextContent('1')
    })
    expect(useNotificationPreferenceStore.getState().isTaskSilenced('1')).toBe(true)
    await waitFor(() => {
      expect(getToastText()).toContain('已静默任务「回归任务」的通知')
    })

    const noticeBefore = Number(screen.getByTestId('notice-count').textContent)
    act(() => {
      handlers.onEvent(makeTaskError(2))
      handlers.onEvent(makeTaskError(3))
      handlers.onEvent(makeTaskError(4))
    })
    await waitFor(() => {
      expect(Number(screen.getByTestId('notice-count').textContent)).toBe(
        noticeBefore + 3
      )
    })
    await waitFor(() => {
      expect(getToastText()).not.toContain('执行报错')
    })

    await user.click(screen.getByRole('button', { name: '取消静默' }))
    await waitFor(() => {
      expect(screen.getByTestId('silenced-state')).toHaveTextContent('')
    })

    act(() => {
      handlers.onEvent(makeTaskError(5))
    })
    await waitFor(() => {
      expect(getToastText()).toContain('任务「回归任务」执行报错（共 1 条）')
    })
  })

  it('全局免打扰开启后不弹通知并持久化到 localStorage，关闭后恢复', async () => {
    const user = userEvent.setup()
    render(<NotificationHarness />)
    const handlers = getHandlers()

    await user.click(screen.getByRole('button', { name: '切换免打扰' }))
    await waitFor(() => {
      expect(screen.getByTestId('dnd-state')).toHaveTextContent('true')
    })
    expect(localStorage.getItem('iatp:notify:v1:prefs:1')).toContain(
      '"dndEnabled":true'
    )
    await waitFor(() => {
      expect(getToastText()).toContain('已开启免打扰')
    })

    act(() => {
      handlers.onEvent(makeTaskError(1))
    })
    await waitFor(() => {
      expect(screen.getByTestId('notice-count')).toHaveTextContent('1')
    })
    expect(getToastText()).not.toContain('执行报错')

    await user.click(screen.getByRole('button', { name: '切换免打扰' }))
    await waitFor(() => {
      expect(screen.getByTestId('dnd-state')).toHaveTextContent('false')
    })

    act(() => {
      handlers.onEvent(makeTaskError(2))
    })
    await waitFor(() => {
      expect(getToastText()).toContain('任务「回归任务」执行报错（共 1 条）')
    })
  })

  it('长文本默认截断摘要，可展开/收起且展开区限高滚动，关闭按钮始终可关闭', async () => {
    const user = userEvent.setup()
    render(<NotificationHarness />)
    const handlers = getHandlers()
    const longMessage = `堆栈信息-${'A'.repeat(4000)}`

    act(() => {
      handlers.onEvent(makeTaskError(1, { content: longMessage }))
    })
    await waitFor(() => {
      expect(getToastElements()).toHaveLength(1)
    })

    const toastEl = getToastElements()[0]
    expect(toastEl.className).toContain('notification-toast')
    const summary = screen.getByTestId('notification-toast-summary')
    const summaryText = summary.querySelector('p')
    expect(summaryText?.className).toContain('line-clamp-2')
    expect(summaryText?.textContent?.length).toBeLessThan(200)
    expect(summaryText?.textContent).not.toContain('A'.repeat(300))

    // 限宽与容器无障碍属性
    const region = screen.getByRole('region', { name: /^通知/ })
    expect(region).toHaveAttribute('aria-live', 'polite')
    const toaster = document.querySelector<HTMLElement>(
      '[data-sonner-toaster]'
    )
    expect(toaster?.style.getPropertyValue('--width')).toContain('min(22rem')

    await user.click(screen.getByRole('button', { name: '查看全部' }))
    const details = await screen.findByTestId('notification-toast-details')
    const detailList = details.querySelector('ul')
    expect(detailList?.className).toContain('max-h-40')
    expect(detailList?.className).toContain('overflow-y-auto')
    expect(details).toHaveTextContent(longMessage)
    expect(screen.getByRole('button', { name: '收起' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '收起' }))
    await waitFor(() => {
      expect(
        screen.queryByTestId('notification-toast-details')
      ).not.toBeInTheDocument()
    })

    const closeButton = screen.getByRole('button', { name: '关闭提示' })
    expect(closeButton).toBeVisible()
    await user.click(closeButton)
    await waitFor(() => {
      expect(getToastElements()).toHaveLength(0)
    })
  })

  it('长文本卡片在样式表中声明了限高与行截断契约', () => {
    const indexCss = readFileSync('src/styles/index.css', 'utf8')
    expect(indexCss).toContain(
      "[data-sonner-toast][data-styled='true'] [data-content]"
    )
    expect(indexCss).toContain('max-height: min(42vh, 16rem)')
    expect(indexCss).toContain('-webkit-line-clamp: 2')
    expect(indexCss).toContain(
      "[data-sonner-toast][data-styled='true'] [data-close-button]"
    )
    expect(indexCss).toContain('z-index: 20 !important')
  })

  it('普通通知按配置自动消失，任务错误汇总需手动关闭', async () => {
    vi.useFakeTimers()
    render(<NotificationHarness />)
    const handlers = getHandlers()

    act(() => {
      handlers.onEvent(makeReportSuccess(1))
    })
    act(() => {
      vi.advanceTimersByTime(1)
    })
    expect(getToastElements()).toHaveLength(1)

    act(() => {
      vi.advanceTimersByTime(5000)
    })
    await act(async () => {
      await Promise.resolve()
    })
    expect(getToastElements()).toHaveLength(0)

    act(() => {
      handlers.onEvent(makeTaskError(1))
    })
    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })
    act(() => {
      vi.advanceTimersByTime(1)
    })
    expect(getToastElements()).toHaveLength(1)

    // 任务错误汇总不自动消失（Infinity）
    act(() => {
      vi.advanceTimersByTime(60_000)
    })
    await act(async () => {
      await Promise.resolve()
    })
    expect(getToastElements()).toHaveLength(1)
  })
})
