/**
 * 通知中心 Popover：免打扰开关、已静默任务恢复、任务错误行「静默该任务」、清除提示入口。
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { NotificationPopover } from '@/components/notification-popover'
import type { AppNotification } from '@/domain/models/notification'

const errorNotice: AppNotification = {
  id: '1:log:1',
  tab: 'notice',
  kind: 'error',
  level: 'error',
  title: '[ERROR] 任务日志',
  content: '任务：回归任务 — 请求失败',
  createdAt: '2026-12-31T00:00:00Z',
  read: false,
  taskId: '1',
  taskName: '回归任务',
  dedupeKey: 'log:1',
  toastGroupKey: 'task-log:1:ERROR',
}

function renderPopover(
  overrides: Partial<React.ComponentProps<typeof NotificationPopover>> = {}
) {
  const handlers = {
    onOpenChange: vi.fn(),
    onTabChange: vi.fn(),
    onMarkAllRead: vi.fn(),
    onToggleDnd: vi.fn(),
    onSilenceTask: vi.fn(),
    onUnsilenceTask: vi.fn(),
    onClearSilencedTasks: vi.fn(),
    onClearToasts: vi.fn(),
  }
  render(
    <NotificationPopover
      open
      unreadCount={1}
      activeTab='notice'
      notice={[errorNotice]}
      announcements={[]}
      {...handlers}
      {...overrides}
    />
  )
  return handlers
}

describe('NotificationPopover 静默与清除入口', () => {
  it('免打扰开关反映状态并触发切换', async () => {
    const user = userEvent.setup()
    const handlers = renderPopover()

    const dndButton = screen.getByRole('button', { name: '免打扰' })
    expect(dndButton).toHaveAttribute('aria-pressed', 'false')
    await user.click(dndButton)
    expect(handlers.onToggleDnd).toHaveBeenCalledTimes(1)
  })

  it('免打扰开启时按钮展示已开启状态与 aria-pressed', () => {
    renderPopover({ dndEnabled: true })
    const dndButton = screen.getByRole('button', { name: '免打扰已开启' })
    expect(dndButton).toHaveAttribute('aria-pressed', 'true')
  })

  it('已静默任务列表展示并可取消静默', async () => {
    const user = userEvent.setup()
    const handlers = renderPopover({
      silencedTasks: [{ taskId: '1', label: '回归任务' }],
    })

    const group = screen.getByRole('group', { name: '已静默任务' })
    expect(group).toHaveTextContent('回归任务')
    const cancelButtons = screen.getAllByRole('button', { name: '取消静默' })
    expect(cancelButtons.length).toBeGreaterThanOrEqual(1)
    await user.click(cancelButtons[0])
    expect(handlers.onUnsilenceTask).toHaveBeenCalledWith('1')
  })

  it('已静默任务列表提供「全部恢复」清空入口', async () => {
    const user = userEvent.setup()
    const handlers = renderPopover({
      silencedTasks: [
        { taskId: '1', label: '回归任务' },
        { taskId: '2', label: '任务 #2' },
      ],
    })

    await user.click(screen.getByRole('button', { name: '全部恢复' }))
    expect(handlers.onClearSilencedTasks).toHaveBeenCalledTimes(1)
  })

  it('错误通知行可静默该任务，已静默任务行显示取消静默', async () => {
    const user = userEvent.setup()
    const handlers = renderPopover()

    await user.click(screen.getByRole('button', { name: '静默该任务' }))
    expect(handlers.onSilenceTask).toHaveBeenCalledWith('1', '回归任务')
  })

  it('已静默任务的错误行按钮变为取消静默', async () => {
    const user = userEvent.setup()
    const handlers = renderPopover({
      silencedTasks: [{ taskId: '1', label: '回归任务' }],
    })

    const buttons = screen.getAllByRole('button', { name: '取消静默' })
    expect(buttons).toHaveLength(2)
    await user.click(buttons[1])
    expect(handlers.onUnsilenceTask).toHaveBeenCalledWith('1')
  })

  it('清除提示入口触发 onClearToasts', async () => {
    const user = userEvent.setup()
    const handlers = renderPopover()

    await user.click(screen.getByRole('button', { name: '清除提示' }))
    expect(handlers.onClearToasts).toHaveBeenCalledTimes(1)
  })
})
