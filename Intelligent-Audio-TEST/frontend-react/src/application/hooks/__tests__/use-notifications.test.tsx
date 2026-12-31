/**
 * useNotifications 通知中心 hook 单测（INT-731 返修回归）：
 * - P3-1：会话内事件序号以持久已读基线为初始值 → 刷新后新事件不被旧持久值吞掉
 * - P3-2：公告已读 id = 内容哈希 → 内容更新自然生成新 id、重新提示未读
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import type { Mock } from 'vitest'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useNotifications } from '@/application/hooks/use-notifications'
import { resetNotificationToastManager } from '@/application/notifications/notification-toast-manager'
import { useSystemOptions } from '@/application/settings/use-system-options'
import {
  isTaskOwnedByUser,
  resolveNotificationNames,
  subscribeNotificationStream,
} from '@/infrastructure/api/notificationApi'
import { useNotificationReadStore } from '@/infrastructure/stores/notification-read-store'
import { useAuthStore } from '@/infrastructure/stores/auth-store'
import { useSiteConfigStore } from '@/infrastructure/stores/site-config-store'
import { DEFAULT_SITE_CONFIG } from '@/domain/models/site'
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

function makeEvent(overrides: Partial<AppNotification> = {}): AppNotification {
  return {
    id: 'task:1:2026-10-18T16:00:00Z',
    tab: 'notice',
    kind: 'task',
    title: '任务 #1',
    content: '进度 50%',
    createdAt: '2026-10-18T16:00:00Z',
    read: false,
    taskId: '1',
    ...overrides,
  }
}

describe('useNotifications', () => {
  beforeEach(() => {
    useAuthStore.setState({ user: makeUser(['sse:read', 'option:read']) })
    useNotificationReadStore.setState({
      lastReadEventSeq: 0,
      readAnnouncementIds: [],
    })
    useSiteConfigStore.setState({
      config: { ...DEFAULT_SITE_CONFIG },
      loaded: true,
    })
    localStorage.clear()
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
  })

  it('P3-1：刷新后事件序号以持久已读基线起步，新事件正确计入未读', async () => {
    useNotificationReadStore.setState({ lastReadEventSeq: 5 })
    const { result } = renderHook(() => useNotifications())

    // 新会话事件到达（seq 从基线 5 递增 → 6 > 5）
    const handlers = mockSubscribe.mock.calls[0][0]
    act(() => {
      handlers.onEvent(makeEvent())
    })

    await waitFor(() => expect(result.current.unreadCount).toBe(1))
    expect(result.current.notice[0].id.startsWith('6:')).toBe(true)

    // 打开面板 → 写已读 → 角标清零
    act(() => result.current.setPopoverOpen(true))
    await waitFor(() => expect(result.current.unreadCount).toBe(0))
  })

  it('P3-2：公告已读 id = 内容哈希，内容更新后重新提示未读', async () => {
    mockUseSystemOptions.mockReturnValue({
      data: { 'site.notice': '公告A' },
      isLoading: false,
    })
    const { result, rerender } = renderHook(() => useNotifications())

    await waitFor(() => expect(result.current.announcements).toHaveLength(1))
    const idA = result.current.announcements[0].id
    expect(idA).toMatch(/^site-notice:/)
    expect(result.current.unreadCount).toBe(1)

    // 打开公告页签即写已读 → 清零
    act(() => result.current.setActiveTab('announcement'))
    await waitFor(() => expect(result.current.unreadCount).toBe(0))

    // 站点公告内容更新 → 内容哈希变新 id → 重新未读
    mockUseSystemOptions.mockReturnValue({
      data: { 'site.notice': '公告B' },
      isLoading: false,
    })
    rerender()
    await waitFor(() => expect(result.current.announcements).toHaveLength(1))
    const idB = result.current.announcements[0].id
    expect(idB).not.toBe(idA)
    expect(result.current.unreadCount).toBe(1)
  })

  it('INT-1289：无 task:read / report:read 时名称解析带 false 门控（不发 /tasks /reports 快照）', async () => {
    const { result } = renderHook(() => useNotifications())

    const handlers = mockSubscribe.mock.calls[0][0]
    act(() => {
      handlers.onEvent(makeEvent())
    })

    await waitFor(() => expect(mockResolveNames).toHaveBeenCalled())
    expect(mockResolveNames).toHaveBeenCalledWith(
      expect.objectContaining({ taskId: '1', kind: 'task' }),
      { task: false, report: false }
    )
    expect(result.current.notice[0].title).toBe('任务 #1')
  })

  it('INT-1289：持 task:read / report:read 时名称解析门控为 true', async () => {
    useAuthStore.setState({
      user: makeUser(['sse:read', 'option:read', 'task:read', 'report:read']),
    })
    renderHook(() => useNotifications())

    const handlers = mockSubscribe.mock.calls[0][0]
    act(() => {
      handlers.onEvent(makeEvent())
    })

    await waitFor(() => expect(mockResolveNames).toHaveBeenCalled())
    expect(mockResolveNames).toHaveBeenCalledWith(
      expect.objectContaining({ taskId: '1', kind: 'task' }),
      { task: true, report: true }
    )
  })

  it('任务日志通知只发给创建人/更新人：非归属用户不入列表、不弹 toast', async () => {
    useAuthStore.setState({
      user: makeUser(['sse:read', 'option:read', 'task:read']),
    })
    mockIsTaskOwned.mockResolvedValue(false)
    const { result } = renderHook(() => useNotifications())

    const handlers = mockSubscribe.mock.calls[0][0]
    act(() => {
      handlers.onEvent(
        makeEvent({ id: 'log:1:x', kind: 'error', dedupeKey: 'log:1' })
      )
    })

    await waitFor(() => expect(mockIsTaskOwned).toHaveBeenCalledWith('1', '1'))
    expect(result.current.notice).toHaveLength(0)
  })

  it('任务日志通知归属用户（创建人/更新人）正常入列表', async () => {
    useAuthStore.setState({
      user: makeUser(['sse:read', 'option:read', 'task:read']),
    })
    mockIsTaskOwned.mockResolvedValue(true)
    const { result } = renderHook(() => useNotifications())

    const handlers = mockSubscribe.mock.calls[0][0]
    act(() => {
      handlers.onEvent(
        makeEvent({ id: 'log:1:x', kind: 'error', dedupeKey: 'log:1' })
      )
    })

    await waitFor(() => expect(result.current.notice).toHaveLength(1))
  })

  it('未登录（guest 视角）：不建立 SSE 订阅，公告取 /home/site 的 site_notice 原文', async () => {
    useAuthStore.setState({ user: null })
    useSiteConfigStore.setState({
      config: { ...DEFAULT_SITE_CONFIG, siteNotice: '第一行公告\n第二行公告' },
      loaded: true,
    })
    mockUseSystemOptions.mockReturnValue({
      data: { 'site.notice': '私有 KV 公告' },
      isLoading: false,
    })

    const { result } = renderHook(() => useNotifications())

    expect(mockSubscribe).not.toHaveBeenCalled()
    await waitFor(() => expect(result.current.announcements).toHaveLength(1))
    expect(result.current.announcements[0].content).toBe('第一行公告\n第二行公告')
    expect(result.current.loading).toBe(false)
  })

  it('已登录但无 option:read（guest 角色持 sse:read）：不订阅 SSE，公告取 site_notice', async () => {
    useAuthStore.setState({
      user: makeUser(['sse:read', 'report:read', 'home:read']),
    })
    useSiteConfigStore.setState({
      config: { ...DEFAULT_SITE_CONFIG, siteNotice: '公开公告' },
      loaded: true,
    })
    mockUseSystemOptions.mockReturnValue({
      data: { 'site.notice': '不应展示的私有 KV 公告' },
      isLoading: false,
    })

    const { result } = renderHook(() => useNotifications())

    expect(mockSubscribe).not.toHaveBeenCalled()
    await waitFor(() => expect(result.current.announcements).toHaveLength(1))
    expect(result.current.announcements[0].content).toBe('公开公告')
  })

  it('持 option:read：公告仍走 system_options.site.notice（不回退）', async () => {
    useAuthStore.setState({
      user: makeUser(['sse:read', 'option:read']),
    })
    useSiteConfigStore.setState({
      config: { ...DEFAULT_SITE_CONFIG, siteNotice: '公开端点公告' },
      loaded: true,
    })
    mockUseSystemOptions.mockReturnValue({
      data: { 'site.notice': '私有 KV 公告' },
      isLoading: false,
    })

    const { result } = renderHook(() => useNotifications())

    await waitFor(() => expect(result.current.announcements).toHaveLength(1))
    expect(result.current.announcements[0].content).toBe('私有 KV 公告')
    expect(mockSubscribe).toHaveBeenCalledTimes(1)
  })

  it('未登录且站点配置未加载完成：公告加载中；加载完成显示空态', async () => {
    useAuthStore.setState({ user: null })
    useSiteConfigStore.setState({
      config: { ...DEFAULT_SITE_CONFIG },
      loaded: false,
    })

    const { result, rerender } = renderHook(() => useNotifications())
    expect(result.current.loading).toBe(true)

    useSiteConfigStore.setState({ loaded: true })
    rerender()
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.announcements).toHaveLength(0)
  })

  it('持 option:read 但 option 查询失败（无数据）：公告回落 site_notice', async () => {
    useAuthStore.setState({
      user: makeUser(['sse:read', 'option:read']),
    })
    useSiteConfigStore.setState({
      config: { ...DEFAULT_SITE_CONFIG, siteNotice: '公开端点公告' },
      loaded: true,
    })
    mockUseSystemOptions.mockReturnValue({
      data: undefined,
      isLoading: false,
    })

    const { result } = renderHook(() => useNotifications())

    await waitFor(() => expect(result.current.announcements).toHaveLength(1))
    expect(result.current.announcements[0].content).toBe('公开端点公告')
  })
})
