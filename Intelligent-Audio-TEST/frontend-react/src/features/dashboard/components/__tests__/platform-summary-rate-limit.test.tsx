/**
 * 工作台 429 限流 / 普通错误降级 UI：
 * - 429：中文限流提示 + 「统计暂不可用」+ 重试按钮，不展示 0 等误导数字；
 * - 普通错误：加载失败提示 + 重试；
 * - 加载中：骨架 + 加载状态，不出现限流/错误文案；
 * - 点「重试」重新发起三个统计查询并在成功后恢复展示。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/infrastructure/api/api-error'
import { PlatformSummary } from '@/features/dashboard/components/platform-summary'
import { RecentTasksPanel } from '@/features/dashboard/components/recent-tasks-panel'
import { SetupGuide } from '@/features/dashboard/components/setup-guide'
import { TopGroupsPanel } from '@/features/dashboard/components/top-groups-panel'

const apiMocks = vi.hoisted(() => ({
  fetchHomeStatsDetails: vi.fn(),
  fetchHomeStatsSummary: vi.fn(),
  fetchTaskDomainStats: vi.fn(),
}))

vi.mock('@/infrastructure/api/home', () => ({
  fetchHomeStatsDetails: apiMocks.fetchHomeStatsDetails,
}))
vi.mock('@/infrastructure/api/home-api', () => ({
  fetchHomeStatsSummary: apiMocks.fetchHomeStatsSummary,
}))
vi.mock('@/infrastructure/api/tasks-api', () => ({
  fetchTaskDomainStats: apiMocks.fetchTaskDomainStats,
}))
vi.mock('@tanstack/react-router', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>()
  return {
    ...actual,
    Link: (props: { children?: ReactNode }) => <a href='#'>{props.children}</a>,
  }
})
vi.mock('@/application/hooks/use-permissions', () => ({
  usePermissions: () => ({
    user: null,
    roleCode: 'admin',
    hasPermission: () => true,
    hasAnyPermission: () => true,
    hasRole: () => true,
  }),
}))

const DETAILS = {
  testCases: { total: 4, groups: 2 },
  tasks: { total: 3, completed: 3, running: 0, failed: 0 },
  devices: { online: 2, offline: 0, total: 2 },
  audioFiles: { total: 5, dry: 5, noise: 0, prompt: 0 },
  playbackDevices: 0,
  apis: { online: 1, offline: 0, total: 1 },
  reports: 6,
  dimensions: { total: 1, withEndpoints: 0, endpoints: 0 },
  updatedAt: null,
}

const SUMMARY = {
  recentTasks: [],
  topGroups: [],
  deviceStatus: { online: 2, offline: 0 },
}

const DOMAIN_STATS = {
  total: 3,
  deleted_total: 0,
  status_counts: { completed: 3 },
  type_counts: { api: 3, e2e: 0, mixed: 0 },
  trend: [],
  granularity: 'day',
}

function renderSummary() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return render(
    <QueryClientProvider client={client}>
      <PlatformSummary />
    </QueryClientProvider>
  )
}

function renderDashboardSections() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return render(
    <QueryClientProvider client={client}>
      <SetupGuide
        steps={[]}
        completedCount={0}
        expanded
        onToggle={() => undefined}
      />
      <PlatformSummary />
      <RecentTasksPanel />
      <TopGroupsPanel />
    </QueryClientProvider>
  )
}

describe('PlatformSummary 限流与错误降级', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('三个统计请求 429：显示中文限流提示与「重试」，点击后重新拉取并恢复数据', async () => {
    const user = userEvent.setup()
    const rateLimited = new ApiError({ httpStatus: 429 })
    apiMocks.fetchHomeStatsDetails.mockRejectedValue(rateLimited)
    apiMocks.fetchHomeStatsSummary.mockRejectedValue(rateLimited)
    apiMocks.fetchTaskDomainStats.mockRejectedValue(rateLimited)

    renderSummary()

    expect(
      await screen.findByText('请求过于频繁，请稍后重试')
    ).toBeInTheDocument()
    expect(screen.getByText('统计暂不可用，请稍后重试')).toBeInTheDocument()
    // 错误态不显示误导的 0 值
    expect(screen.queryByText('0 个已完成')).not.toBeInTheDocument()
    expect(screen.queryByText('0 台在线')).not.toBeInTheDocument()

    apiMocks.fetchHomeStatsDetails.mockResolvedValue(DETAILS)
    apiMocks.fetchHomeStatsSummary.mockResolvedValue(SUMMARY)
    apiMocks.fetchTaskDomainStats.mockResolvedValue(DOMAIN_STATS)

    await user.click(screen.getByRole('button', { name: '重试' }))

    await waitFor(() => {
      expect(apiMocks.fetchHomeStatsDetails).toHaveBeenCalledTimes(2)
      expect(apiMocks.fetchHomeStatsSummary).toHaveBeenCalledTimes(2)
      expect(apiMocks.fetchTaskDomainStats).toHaveBeenCalledTimes(2)
    })
    expect(await screen.findByText('3 个已完成')).toBeInTheDocument()
    expect(screen.queryByText('请求过于频繁，请稍后重试')).not.toBeInTheDocument()
  })

  it('普通错误：显示加载失败提示与「重试」，不套用限流文案', async () => {
    const serverError = new ApiError({ httpStatus: 500 })
    apiMocks.fetchHomeStatsDetails.mockRejectedValue(serverError)
    apiMocks.fetchHomeStatsSummary.mockRejectedValue(serverError)
    apiMocks.fetchTaskDomainStats.mockRejectedValue(serverError)

    renderSummary()

    expect(await screen.findByText('统计加载失败')).toBeInTheDocument()
    expect(
      screen.getByText('请检查网络或后端服务后重试')
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument()
    expect(screen.queryByText('请求过于频繁，请稍后重试')).not.toBeInTheDocument()
  })

  it('加载中：显示加载状态与骨架，不出现限流/错误文案', () => {
    const pending = new Promise(() => undefined)
    apiMocks.fetchHomeStatsDetails.mockReturnValue(pending)
    apiMocks.fetchHomeStatsSummary.mockReturnValue(pending)
    apiMocks.fetchTaskDomainStats.mockReturnValue(pending)

    renderSummary()

    expect(screen.getByRole('status')).toHaveTextContent('统计加载中')
    expect(screen.queryByText('请求过于频繁，请稍后重试')).not.toBeInTheDocument()
    expect(screen.queryByText('统计加载失败')).not.toBeInTheDocument()
  })

  it('仪表盘各区块同时 429：只保留一份限流提示与重试，面板不回落空态，引导卡不显示 0 值', async () => {
    const rateLimited = new ApiError({ httpStatus: 429 })
    apiMocks.fetchHomeStatsDetails.mockRejectedValue(rateLimited)
    apiMocks.fetchHomeStatsSummary.mockRejectedValue(rateLimited)
    apiMocks.fetchTaskDomainStats.mockRejectedValue(rateLimited)

    renderDashboardSections()

    expect(
      await screen.findAllByText('请求过于频繁，请稍后重试')
    ).toHaveLength(1)
    expect(screen.getAllByRole('button', { name: '重试' })).toHaveLength(1)
    expect(screen.queryByText('发起第一次测试后，最近任务会显示在这里')).not.toBeInTheDocument()
    expect(screen.queryByText('在用例管理中创建分组后，这里会显示排行')).not.toBeInTheDocument()
    expect(screen.getAllByText('统计暂不可用').length).toBeGreaterThanOrEqual(2)
    expect(screen.queryByText('0 台在线')).not.toBeInTheDocument()
    expect(screen.queryByText('0 条')).not.toBeInTheDocument()
    expect(screen.queryByText('0 份')).not.toBeInTheDocument()
  })
})
