/**
 * NotificationPopover 公告完整展示回归：
 * - 公告页签：多行公告保留换行（whitespace-pre-line）、不截断（无 line-clamp），位于滚动区内
 * - 通知页签：事件项维持原样（line-clamp-2 截断）
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { NotificationPopover } from '@/components/notification-popover'
import type { AppNotification } from '@/domain/models/notification'

function makeAnnouncement(content: string): AppNotification {
  return {
    id: 'site-notice:abc',
    tab: 'announcement',
    title: '站点公告',
    content,
    createdAt: '',
    read: false,
    kind: 'task',
  }
}

function makeNoticeEvent(): AppNotification {
  return {
    id: '1:task:1',
    tab: 'notice',
    title: '任务 #1',
    content: '进度 50%',
    createdAt: '2026-10-18T16:00:00Z',
    read: false,
    kind: 'task',
  }
}

function renderPopover(
  activeTab: 'notice' | 'announcement',
  notice: AppNotification[],
  announcements: AppNotification[]
) {
  return render(
    <NotificationPopover
      open
      onOpenChange={vi.fn()}
      unreadCount={1}
      activeTab={activeTab}
      onTabChange={vi.fn()}
      notice={notice}
      announcements={announcements}
      loading={false}
      onMarkAllRead={vi.fn()}
    />
  )
}

describe('NotificationPopover 公告展示', () => {
  it('公告页签：多行公告完整展示（保留换行、不截断）且位于滚动区内', async () => {
    const content = '第一行更新公告\n第二行更新公告\n第三行更新公告\n第四行更新公告'
    renderPopover('announcement', [], [makeAnnouncement(content)])

    const paragraph = await screen.findByText(/第一行更新公告/)
    expect(paragraph.tagName).toBe('P')
    expect(paragraph.textContent).toBe(content)
    expect(paragraph.className).toContain('whitespace-pre-line')
    expect(paragraph.className).not.toContain('line-clamp')
    expect(
      paragraph.closest('[data-slot="scroll-area-viewport"]')
    ).not.toBeNull()
  })

  it('通知页签：事件项保持两行截断（line-clamp-2）', async () => {
    renderPopover('notice', [makeNoticeEvent()], [])

    const paragraph = await screen.findByText('进度 50%')
    expect(paragraph.tagName).toBe('P')
    expect(paragraph.className).toContain('line-clamp-2')
    expect(paragraph.className).not.toContain('whitespace-pre-line')
  })
})
